import {
  appRollbackNotice, appStatusText, appUpdateAction, canInstallApp, canReinstallApp,
  canRollbackApp, downloadPercent, formatBytes, hasPendingAppUpdate, isNewerVersion,
  parseAppUpdate, parseReleaseMarkdown, SIZE_UNKNOWN,
} from "./core/update-center.js"

/**
 * 程序更新界面：侧栏更新图标、设置页更新分区与居中更新弹窗。
 *
 * 三处入口共用一份 `/api/update/app` 状态。数据解析与可用性判断放在
 * `core/update-center.js`，本文件只负责 DOM、请求、轮询与确认对话框。
 * 所有输出走 textContent，不拼 innerHTML。
 */

const DOWNLOAD_POLL_MS = 800
const INSTALL_POLL_MS = 2000
// helper 自身最多等旧进程 300 秒退出,再加两次重命名重试与重启;留到 7 分钟。
// 低于这个值会在正常安装还没结束时误报超时。
const INSTALL_WAIT_MS = 420000
const INSTALL_SETTLE_MS = 4000
const INSTALL_TIMEOUT_TEXT = "等待服务重启超时，请重新打开程序查看安装结果。"
const STARTUP_POLL_MS = 2000
const STARTUP_POLL_LIMIT = 30
const DATE_FORMAT = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit",
})
const STAMP_FORMAT = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
})

/**
 * 取元素；缺元素时返回 null。
 * @param {string} selector - CSS 选择器。
 * @returns {Element|null} 元素。
 */
function $(selector) {
  return document.querySelector(selector)
}

/**
 * 把 ISO 时间格式成年月日；无法解析时返回空串。
 * @param {unknown} value - ISO 时间。
 * @returns {string} 如 `2026/11/13`。
 */
function formatDate(value) {
  if (typeof value !== "string" || !value) return ""
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? "" : DATE_FORMAT.format(date)
}

/**
 * 把 ISO 时间格式成月日与时分；无法解析时返回空串。
 * @param {unknown} value - ISO 时间。
 * @returns {string} 如 `11/13 14:02`。
 */
function formatStamp(value) {
  if (typeof value !== "string" || !value) return ""
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? "" : STAMP_FORMAT.format(date)
}

/**
 * 把错误翻成可读文案；网络失败单独给一句人话。
 * @param {unknown} error - 捕获到的错误。
 * @param {string} fallback - 没有可用信息时的兜底。
 * @returns {string} 可展示的文案。
 */
function readableError(error, fallback) {
  const message = error && typeof error.message === "string" ? error.message.trim() : ""
  if (!message) return fallback
  if (/failed to fetch|networkerror|fetch failed|load failed/iu.test(message)) {
    return "无法连接服务，请确认服务仍在运行。"
  }
  return message
}

/**
 * 在指定区域显示错误。
 * @param {Element|null} node - 错误容器。
 * @param {string} message - 错误文案；空串时隐藏。
 * @returns {void}
 */
function showError(node, message) {
  if (!node) return
  node.hidden = !message
  node.textContent = message
}

/**
 * 把行内 token 写入容器；换行渲染成 `<br>`，所有文本走 textContent。
 * @param {Element} container - 目标容器。
 * @param {Array<object>} tokens - `parseReleaseInline` 的结果。
 * @returns {void}
 */
function appendInline(container, tokens) {
  for (const token of tokens) {
    if (!token || typeof token !== "object") continue
    if (token.type === "text") {
      const parts = String(token.text || "").split("\n")
      parts.forEach((part, index) => {
        if (part) container.appendChild(document.createTextNode(part))
        if (index < parts.length - 1) container.appendChild(document.createElement("br"))
      })
      continue
    }
    if (token.type === "link") {
      const link = document.createElement("a")
      link.href = token.href
      link.target = "_blank"
      link.rel = "noopener noreferrer"
      appendInline(link, token.children || [])
      container.appendChild(link)
      continue
    }
    const tag = token.type === "strong" ? "strong"
      : token.type === "em" ? "em"
        : token.type === "strike" ? "del"
          : token.type === "code" ? "code" : ""
    if (!tag) continue
    const node = document.createElement(tag)
    if (tag === "code") {
      node.textContent = String(token.text || "")
    } else {
      appendInline(node, token.children || [])
    }
    container.appendChild(node)
  }
}

/**
 * 把 Markdown 块渲染成 DOM。
 * @param {Element} container - 目标容器。
 * @param {Array<object>} blocks - `parseReleaseMarkdown` 的结果。
 * @returns {void}
 */
function appendMarkdownBlocks(container, blocks) {
  for (const block of blocks) {
    if (!block || typeof block !== "object") continue
    if (block.type === "heading") {
      const heading = document.createElement("h5")
      heading.dataset.level = String(block.level || 1)
      appendInline(heading, block.children || [])
      container.appendChild(heading)
    } else if (block.type === "paragraph") {
      const paragraph = document.createElement("p")
      appendInline(paragraph, block.children || [])
      container.appendChild(paragraph)
    } else if (block.type === "list") {
      const list = document.createElement(block.ordered ? "ol" : "ul")
      for (const item of block.items || []) {
        const row = document.createElement("li")
        appendInline(row, item)
        list.appendChild(row)
      }
      container.appendChild(list)
    } else if (block.type === "code") {
      const pre = document.createElement("pre")
      const code = document.createElement("code")
      code.textContent = String(block.text || "")
      pre.appendChild(code)
      container.appendChild(pre)
    } else if (block.type === "quote") {
      const quote = document.createElement("blockquote")
      appendMarkdownBlocks(quote, block.blocks || [])
      container.appendChild(quote)
    } else if (block.type === "rule") {
      container.appendChild(document.createElement("hr"))
    }
  }
}

/**
 * 渲染发布说明；空说明显示一句兜底，不留空白框。
 * 同一份说明只渲染一次，下载轮询不会反复清空滚动位置。
 * @param {Element|null} container - 目标容器。
 * @param {string} markdown - 发布说明。
 * @param {string} emptyText - 没有内容时的提示。
 * @param {string} key - 当前内容的版本与说明指纹。
 * @returns {void}
 */
function renderReleaseNotes(container, markdown, emptyText, key) {
  if (!container) return
  if (container.dataset.renderKey === key) return
  const blocks = parseReleaseMarkdown(markdown)
  container.textContent = ""
  if (!blocks.length) {
    container.textContent = emptyText
  } else {
    appendMarkdownBlocks(container, blocks)
  }
  container.dataset.renderKey = key
}

/**
 * 列出容器内可聚焦且可见的元素。
 * @param {Element} root - 容器。
 * @returns {Element[]} 可聚焦元素。
 */
function focusables(root) {
  return Array.from(root.querySelectorAll(
    'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
  )).filter((node) => !node.disabled && !node.hidden && !node.closest("[hidden]"))
}

/**
 * 把 Tab 焦点留在容器内。
 * @param {Element} container - 容器。
 * @param {KeyboardEvent} event - 键盘事件。
 * @returns {void}
 */
function trapTab(container, event) {
  const items = focusables(container)
  if (!items.length) return
  const first = items[0]
  const last = items[items.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

/**
 * 创建程序更新界面，并绑定侧栏图标、设置页与弹窗。
 *
 * @param {{fetchImpl?: typeof fetch, isLocal?: (() => boolean|Promise<boolean>)|boolean,
 *   toast?: (message: string) => void, lockBody?: (lock: boolean) => void}} [options]
 *   依赖注入：请求实现、本机判定、toast 与滚动锁。isLocal 可以是同步布尔或
 *   返回 Promise 的函数，结果在首次成功后缓存。
 * @returns {{open: (trigger?: Element) => void, close: (returnFocus?: boolean) => void,
 *   refresh: () => void}} 控制器；页面已自动绑定，无需再调用。
 */
export function createUpdateCenter(options = {}) {
  const fetchImpl = typeof options.fetchImpl === "function"
    ? options.fetchImpl
    : typeof fetch === "function" ? fetch : null
  const isLocal = typeof options.isLocal === "function"
    ? options.isLocal
    : () => options.isLocal === true
  const toast = typeof options.toast === "function" ? options.toast : () => {}
  const lockBody = typeof options.lockBody === "function" ? options.lockBody : () => {}

  const el = {
    badgeBtn: $("#updateBtn"),
    badgeDot: $("#updateBadge"),
    modal: $("#updatePrompt"),
    modalScrim: $("#updatePromptScrim"),
    modalClose: $("#updatePromptClose"),
    modalTitle: $("#updatePromptTitle"),
    modalCurrent: $("#updatePromptCurrent"),
    modalNext: $("#updatePromptNext"),
    modalLede: $("#updatePromptLede"),
    modalWarn: $("#updatePromptWarn"),
    modalNotes: $("#updatePromptNotes"),
    modalNotesVersion: $("#updatePromptNotesVersion"),
    modalNotesDate: $("#updatePromptNotesDate"),
    modalRelease: $("#updatePromptRelease"),
    modalProgress: $("#updatePromptProgress"),
    modalProgressText: $("#updatePromptProgressText"),
    modalProgressPct: $("#updatePromptProgressPct"),
    modalProgressBar: $("#updatePromptProgressBar"),
    modalInstalling: $("#updatePromptInstalling"),
    modalError: $("#updatePromptError"),
    modalAction: $("#updatePromptDownload"),
    modalLater: $("#updatePromptLater"),
    settingsBanner: $("#settingsUpdateBanner"),
    settingsBannerText: $("#settingsUpdateBannerText"),
    settingsBannerOpen: $("#settingsUpdateOpen"),
    settingsUpdateState: $("#settingsUpdateState"),
    settingsChecked: $("#settingsUpdateChecked"),
    settingsMeta: $("#settingsUpdateMeta"),
    settingsCheck: $("#settingsUpdateCheck"),
    settingsError: $("#settingsUpdateError"),
    settingsProgress: $("#settingsUpdateProgress"),
    settingsProgressText: $("#settingsUpdateProgressText"),
    settingsProgressPct: $("#settingsUpdateProgressPct"),
    settingsProgressBar: $("#settingsUpdateProgressBar"),
    settingsInstalling: $("#settingsUpdateInstalling"),
    settingsLastResult: $("#settingsUpdateLastResult"),
    settingsNotesWrap: $("#settingsUpdateNotesWrap"),
    settingsNotesTitle: $("#settingsUpdateNotesTitle"),
    settingsNotes: $("#settingsUpdateNotes"),
    settingsRelease: $("#settingsUpdateRelease"),
    settingsAction: $("#settingsUpdateAction"),
    settingsRollback: $("#settingsUpdateRollback"),
    settingsRollbackNote: $("#settingsUpdateRollbackNote"),
    dialog: $("#ucDialog"),
    dialogScrim: $("#ucDialogScrim"),
    dialogTitle: $("#ucDialogTitle"),
    dialogLede: $("#ucDialogLede"),
    dialogNote: $("#ucDialogNote"),
    dialogError: $("#ucDialogError"),
    dialogCancel: $("#ucDialogCancel"),
    dialogConfirm: $("#ucDialogConfirm"),
  }

  if (!el.badgeBtn || !el.modal) {
    return { open() {}, close() {}, refresh() {} }
  }

  const settingsDialog = $("#drawer")
  let appDoc = null
  let localValue = false
  let localResolved = false
  let localPromise = null
  let appToken = 0
  const busy = new Set()
  let pollTimer = 0
  let pollBusy = false
  let installing = false
  let installingMode = "install"
  let installingAt = 0
  let installTimedOut = false
  let autoChecked = false
  let startupTimer = 0
  let startupAttempt = 0
  let dialogConfig = null
  let dialogTrigger = null
  let modalOpen = false
  let modalTrigger = null
  let loadError = ""
  let actionError = ""

  /**
   * 设置弹窗是否打开。
   * @returns {boolean} 打开时返回 true。
   */
  function settingsOpen() {
    return Boolean(settingsDialog && !settingsDialog.hidden)
  }

  /**
   * 设置里的更新分区是否正在显示。
   * @returns {boolean} 显示时返回 true。
   */
  function settingsVisible() {
    const panel = document.querySelector('[data-panel="update"]')
    return Boolean(panel && !panel.hidden && settingsOpen())
  }

  /**
   * 当前是否有严格更高的版本待处理。
   * @returns {boolean} 有待处理更新时返回 true。
   */
  function updatePending() {
    return hasPendingAppUpdate(appDoc)
  }

  /**
   * 当前更新是否正在下载。
   * @returns {boolean} 下载中返回 true。
   */
  function downloadingNow() {
    return Boolean(appDoc)
      && (appDoc.state === "downloading" || appDoc.download.state === "downloading")
  }

  /**
   * 当前更新是否正在安装。
   * @returns {boolean} 安装中返回 true。
   */
  function installingNow() {
    return installing || Boolean(appDoc && appDoc.state === "installing")
  }

  /**
   * 本次安装开始的时刻(毫秒)。
   *
   * 优先用本页按下安装时记录的时间,其次用服务端状态里的 `installStartedAt`;
   * 页面刷新后本地记录丢失,服务端时间仍能判断等待是否超时。
   * @returns {number} 毫秒时间戳;两处都未知时为 0。
   */
  function installingSince() {
    const stamps = []
    if (installing && installingAt > 0) stamps.push(installingAt)
    const server = appDoc && appDoc.installStartedAt ? Date.parse(appDoc.installStartedAt) : NaN
    if (Number.isFinite(server)) stamps.push(server)
    return stamps.length ? Math.min(...stamps) : 0
  }

  /**
   * 主页与设置共用的程序状态文案。
   * @param {object|null} doc - 程序更新状态。
   * @returns {{message: string, tone: "ok"|"warn"|"error"|""}} 文案与语气。
   */
  function homeStateText(doc) {
    if (!doc) return { message: "正在读取程序更新状态…", tone: "" }
    if (!doc.enabled || !doc.repo) {
      return { message: "当前构建未配置程序更新源", tone: "" }
    }
    if (busy.has("check") || doc.state === "checking") {
      return { message: "正在检查程序更新…", tone: "" }
    }
    const release = doc.release
    if (release && release.version && isNewerVersion(release.version, doc.currentVersion)) {
      // 安装中优先于「已下载」:安装期间下载状态仍是 downloaded,先判它会把
      // 「正在安装」显示成「待安装」。
      if (installingNow()) {
        return installTimedOut
          ? { message: INSTALL_TIMEOUT_TEXT, tone: "error" }
          : { message: "正在安装程序更新…", tone: "warn" }
      }
      if (downloadingNow()) {
        const percent = downloadPercent(doc)
        return {
          message: "正在下载程序更新" + (percent === null ? "…" : " " + percent + "%"),
          tone: "warn",
        }
      }
      if (doc.download.state === "downloaded") {
        return { message: "程序更新已下载，待安装 v" + release.version, tone: "warn" }
      }
      return { message: "有新版本 v" + release.version, tone: "warn" }
    }
    if (doc.state === "current") {
      return {
        message: "程序已是最新" + (doc.currentVersion ? " · v" + doc.currentVersion : ""),
        tone: "ok",
      }
    }
    if (doc.state === "installing") return { message: "正在安装程序更新…", tone: "warn" }
    if (doc.state === "error") return { message: "程序更新检查失败", tone: "error" }
    if (doc.state === "idle") return { message: "程序更新尚未检查", tone: "" }
    return { message: appStatusText(doc), tone: "" }
  }

  /**
   * 把状态写进设置页；非本机只说明限制，不冒充「正在读取」。
   * @param {{message: string, tone: "ok"|"warn"|"error"|""}|null} state - 状态文案。
   * @returns {void}
   */
  function syncSettingsState(state) {
    if (!el.settingsUpdateState) return
    let message = "正在读取…"
    let tone = ""
    if (localResolved && !localValue) {
      message = "仅本机可检查"
    } else if (state) {
      message = state.message
      tone = state.tone
    }
    el.settingsUpdateState.textContent = message
    if (tone) el.settingsUpdateState.dataset.tone = tone
    else el.settingsUpdateState.removeAttribute("data-tone")
  }

  /**
   * 同步侧栏更新图标、红点与无障碍文案；没有更新时整块隐藏。
   * @returns {void}
   */
  function syncUpdateBadge() {
    const pending = updatePending()
    if (el.badgeDot) el.badgeDot.hidden = !pending
    if (!el.badgeBtn) return
    el.badgeBtn.hidden = !pending
    el.badgeBtn.setAttribute("aria-expanded", modalOpen ? "true" : "false")
    if (!pending) {
      el.badgeBtn.removeAttribute("data-state")
      return
    }
    const version = appDoc && appDoc.release ? appDoc.release.version : ""
    const label = version ? "程序更新：v" + version + " 可用" : "程序更新"
    el.badgeBtn.setAttribute("aria-label", label)
    el.badgeBtn.title = label
    el.badgeBtn.dataset.state = appDoc && appDoc.download.state === "downloaded"
      ? "ready"
      : "available"
  }

  /**
   * 读取一次本机判定；成功后缓存，失败时允许下次重试。
   * @returns {Promise<boolean>} 是否本机访问。
   */
  function readLocal() {
    if (localPromise) return localPromise
    localPromise = Promise.resolve()
      .then(() => isLocal())
      .then((value) => {
        localValue = value === true
        localResolved = true
        renderAll()
        return localValue
      })
      .catch(() => {
        localPromise = null
        syncSettingsState({ message: "无法读取本机状态", tone: "error" })
        return false
      })
    return localPromise
  }

  /**
   * 读取错误响应正文：去掉开头的状态码，只留原因。
   * @param {Response} response - 非 2xx 响应。
   * @returns {Promise<never>} 抛出带原因的错误。
   */
  function readFailure(response) {
    return Promise.resolve()
      .then(() => response.text())
      .catch(() => "")
      .then((body) => {
        const message = String(body || "").replace(/^\s*\d{3}\s+/u, "").trim()
        throw new Error(message || "请求失败（" + response.status + "）。")
      })
  }

  /**
   * 发同源请求并解析 JSON；失败时抛中文错误。
   * @param {string} path - 请求地址。
   * @param {{method?: string, body?: string}} [init] - 请求参数。
   * @returns {Promise<object>} JSON 文档；空响应为 `{}`。
   */
  function requestJSON(path, init) {
    if (typeof fetchImpl !== "function") {
      return Promise.reject(new Error("当前环境不支持网络请求。"))
    }
    const config = Object.assign({
      cache: "no-store",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    }, init || {})
    if (config.body !== undefined) {
      config.headers = Object.assign({}, config.headers, { "Content-Type": "application/json" })
    }
    return Promise.resolve()
      .then(() => fetchImpl(path, config))
      .then((response) => {
        if (!response) throw new Error("服务没有响应。")
        if (response.ok) {
          if (response.status === 204) return {}
          return response.json().catch(() => ({}))
        }
        return readFailure(response)
      })
  }

  /**
   * 上一版安装或回滚的结果文案；没有记录时返回空串。
   * @param {object|null} result - `lastResult`。
   * @returns {string} 可展示的文案。
   */
  function lastResultText(result) {
    if (!result) return ""
    const mode = result.mode === "rollback" ? "回滚" : "安装"
    const version = result.version ? " " + result.version : ""
    const at = result.at ? "（" + formatStamp(result.at) + "）" : ""
    return result.ok
      ? "上次" + mode + version + "完成" + at
      : "上次" + mode + "未完成" + (result.message ? "：" + result.message : "") + at
  }

  /**
   * 把下载进度写进设置页或弹窗。
   * @param {{wrap: Element|null, text: Element|null, pct: Element|null,
   *   bar: Element|null}} nodes - 目标节点。
   * @returns {void}
   */
  function renderProgress(nodes) {
    if (!nodes.wrap) return
    const active = downloadingNow()
    nodes.wrap.hidden = !active
    if (!active || !appDoc) return
    const percent = downloadPercent(appDoc)
    const total = appDoc.download.total
    if (nodes.text) {
      nodes.text.textContent = total > 0
        ? "已下载 " + formatBytes(appDoc.download.done) + " / " + formatBytes(total)
        : "正在下载…"
    }
    if (nodes.pct) nodes.pct.textContent = percent === null ? "—" : percent + "%"
    if (nodes.bar) {
      if (percent === null) nodes.bar.removeAttribute("value")
      else nodes.bar.value = percent
    }
  }

  /**
   * 更新设置页的版本、横幅、说明与动作。
   * @returns {void}
   */
  function renderSettings() {
    const doc = appDoc
    const state = homeStateText(doc)
    if (localResolved && !localValue) {
      syncSettingsState({ message: "仅本机可检查", tone: "" })
    } else if (loadError) {
      syncSettingsState({ message: loadError, tone: "error" })
    } else {
      syncSettingsState(state)
    }

    if (el.settingsChecked) {
      el.settingsChecked.textContent = doc && doc.checkedAt
        ? formatStamp(doc.checkedAt)
        : "尚未检查"
    }
    if (el.settingsMeta) {
      const repo = doc && doc.repo ? doc.repo : ""
      el.settingsMeta.textContent = repo
        ? "更新源：GitHub · " + repo + "。仅本机可安装。"
        : "程序更新源由构建常量决定，运行期不能修改。"
      el.settingsMeta.hidden = false
    }

    const release = doc && updatePending() ? doc.release : null
    if (el.settingsBanner) {
      el.settingsBanner.hidden = !release
      if (release) {
        let label = "v" + release.version + " 可用"
        if (installingNow()) {
          label = installTimedOut ? "安装可能未完成" : "正在安装 v" + release.version
        } else if (doc.download.state === "downloaded") label = "v" + release.version + " 已下载，待安装"
        else if (downloadingNow()) {
          const percent = downloadPercent(doc)
          label = "正在下载 v" + release.version + (percent === null ? "…" : " " + percent + "%")
        }
        if (el.settingsBannerText) el.settingsBannerText.textContent = label
        if (el.settingsBannerOpen) el.settingsBannerOpen.disabled = installingNow()
      }
    }

    if (el.settingsCheck) {
      const checking = busy.has("check") || Boolean(doc && doc.state === "checking")
      const blocked = downloadingNow() || installingNow()
      el.settingsCheck.disabled = checking || blocked || !(doc && doc.enabled === true)
      el.settingsCheck.textContent = checking ? "检查中…" : "检查更新"
    }

    renderProgress({
      wrap: el.settingsProgress,
      text: el.settingsProgressText,
      pct: el.settingsProgressPct,
      bar: el.settingsProgressBar,
    })

    if (el.settingsInstalling) {
      el.settingsInstalling.hidden = !installingNow() || installTimedOut
      el.settingsInstalling.textContent = installingMode === "rollback"
        ? "正在回滚，页面会短暂断开。"
        : "正在安装，页面会短暂断开。"
    }
    if (el.settingsLastResult) {
      const resultText = doc ? lastResultText(doc.lastResult) : ""
      el.settingsLastResult.hidden = !resultText
      el.settingsLastResult.textContent = resultText
    }

    if (el.settingsNotesWrap) {
      el.settingsNotesWrap.hidden = !release
      if (release) {
        if (el.settingsNotesTitle) {
          el.settingsNotesTitle.textContent = "v" + release.version + " 更新内容"
        }
        renderReleaseNotes(
          el.settingsNotes,
          release.notes,
          "这次发布没有填写更新内容。",
          release.version + "\n" + release.notes,
        )
        if (el.settingsRelease) {
          const pageUrl = release.pageUrl || ""
          el.settingsRelease.hidden = !pageUrl
          if (pageUrl) el.settingsRelease.href = pageUrl
          else el.settingsRelease.removeAttribute("href")
        }
      }
    }

    const action = appUpdateAction(doc, localValue)
    if (el.settingsAction) {
      el.settingsAction.hidden = action.mode === "none"
      el.settingsAction.textContent = action.label
      el.settingsAction.disabled = action.disabled
      el.settingsAction.dataset.mode = action.mode
    }

    const rollbackReady = canRollbackApp(doc)
    if (el.settingsRollback) {
      el.settingsRollback.hidden = !rollbackReady
      el.settingsRollback.disabled = !localValue
      if (rollbackReady) {
        el.settingsRollback.textContent = doc.backup.version
          ? "回滚到 " + doc.backup.version
          : "回滚上一版"
      }
    }
    if (el.settingsRollbackNote) {
      el.settingsRollbackNote.hidden = !rollbackReady
      el.settingsRollbackNote.textContent = rollbackReady ? appRollbackNotice(doc) : ""
    }

    showError(el.settingsError, actionError || loadError)
  }

  /**
   * 更新居中弹窗；与设置页共用同一份状态。
   * @returns {void}
   */
  function renderModal() {
    if (!modalOpen) return
    if (!updatePending()) {
      close(false)
      return
    }
    const doc = appDoc
    const release = doc.release
    const current = doc.currentVersion || "未知"
    const published = formatDate(release.publishedAt)
    const downloading = downloadingNow()
    const downloaded = doc.download.state === "downloaded"
    const installingModeNow = installingNow()

    if (el.modalTitle) {
      el.modalTitle.textContent = installingModeNow
        ? "正在安装更新"
        : downloaded ? "更新已就绪" : "有可用更新"
    }
    if (el.modalCurrent) el.modalCurrent.textContent = current
    if (el.modalNext) el.modalNext.textContent = release.version

    let lede = published ? "发布于 " + published + "。" : ""
    if (Number(release.bytes) > 0) lede += "整包 " + formatBytes(release.bytes) + "。"
    if (installingModeNow) lede += "安装期间服务会重启，页面会短暂断开。"
    else if (downloaded) lede += "更新已下载，安装后重启服务即可完成。"
    else if (downloading) {
      const percent = downloadPercent(doc)
      lede += "正在下载更新" + (percent === null ? "…" : " " + percent + "%") + "，完成后按钮会变成安装。"
    } else {
      lede += "先下载更新，下载完成后在同一位置安装。"
    }
    if (el.modalLede) el.modalLede.textContent = lede
    if (el.modalWarn) el.modalWarn.hidden = release.destructive !== true

    if (el.modalNotesVersion) el.modalNotesVersion.textContent = "v" + release.version
    if (el.modalNotesDate) el.modalNotesDate.textContent = published
    renderReleaseNotes(
      el.modalNotes,
      release.notes,
      "这次发布没有填写更新内容。",
      release.version + "\n" + release.notes,
    )
    if (el.modalRelease) {
      const pageUrl = release.pageUrl || ""
      el.modalRelease.hidden = !pageUrl
      if (pageUrl) el.modalRelease.href = pageUrl
      else el.modalRelease.removeAttribute("href")
    }

    renderProgress({
      wrap: el.modalProgress,
      text: el.modalProgressText,
      pct: el.modalProgressPct,
      bar: el.modalProgressBar,
    })

    if (el.modalInstalling) el.modalInstalling.hidden = !installingModeNow

    const action = appUpdateAction(doc, localValue)
    if (el.modalAction) {
      el.modalAction.textContent = action.label
      el.modalAction.disabled = action.disabled
      el.modalAction.dataset.mode = action.mode
    }

    showError(el.modalError, actionError || doc.download.error || "")
  }

  /**
   * 重画三处入口。
   * @returns {void}
   */
  function renderAll() {
    syncUpdateBadge()
    renderSettings()
    renderModal()
  }

  /**
   * 自动检查一次程序更新：本机、已启用、有仓库且状态仍是 idle。
   * @returns {void}
   */
  function maybeAutoCheck() {
    if (autoChecked || !appDoc) return
    if (!appDoc.enabled || !appDoc.repo || appDoc.state !== "idle") return
    readLocal().then((local) => {
      if (!local || autoChecked) return
      if (!appDoc || appDoc.state !== "idle" || !appDoc.enabled || !appDoc.repo) return
      autoChecked = true
      checkApp()
    })
  }

  /**
   * 启动时后台检查可能还没结束：状态仍是「尚未检查」时有限轮询。
   * 拿到结果后只更新侧栏图标，不自动弹任何提示。
   * @returns {void}
   */
  function scheduleStartupPoll() {
    window.clearTimeout(startupTimer)
    startupTimer = 0
    if (startupAttempt >= STARTUP_POLL_LIMIT) return
    if (!appDoc || !appDoc.enabled || appDoc.state !== "idle") return
    if (modalOpen || settingsVisible()) return
    startupTimer = window.setTimeout(() => {
      startupTimer = 0
      startupAttempt += 1
      if (!appDoc || !appDoc.enabled || appDoc.state !== "idle") return
      if (modalOpen || settingsVisible()) return
      loadApp().then(scheduleStartupPoll)
    }, STARTUP_POLL_MS)
  }

  /**
   * 读取程序更新状态。
   * @returns {Promise<void>} 完成后重画。
   */
  function loadApp() {
    const token = ++appToken
    loadError = ""
    return requestJSON("/api/update/app")
      .then((doc) => {
        if (token !== appToken) return
        appDoc = parseAppUpdate(doc)
        loadError = ""
        actionError = ""
        renderAll()
      })
      .catch((error) => {
        if (token !== appToken) return
        loadError = readableError(error, "更新状态读取失败，请重新读取。")
        renderAll()
      })
  }

  /**
   * 主动检查程序更新；可能耗时几秒。
   * @returns {void}
   */
  function checkApp() {
    if (busy.has("check")) return
    busy.add("check")
    loadError = ""
    actionError = ""
    renderAll()
    requestJSON("/api/update/app/check", { method: "POST" })
      .then((doc) => {
        appDoc = parseAppUpdate(doc)
        loadError = ""
      })
      .catch((error) => {
        loadError = readableError(error, "检查更新失败，请稍后再试。")
      })
      .then(() => {
        busy.delete("check")
        renderAll()
        syncPoll()
      })
  }

  /**
   * 开始后台下载更新。
   * @returns {void}
   */
  function downloadApp() {
    if (busy.has("download") || !updatePending()) return
    busy.add("download")
    actionError = ""
    renderAll()
    requestJSON("/api/update/app/download", { method: "POST" })
      .then((doc) => {
        appDoc = parseAppUpdate(doc)
        if (appDoc.download.state === "downloaded") toast("更新已下载，可以安装。")
      })
      .catch((error) => {
        actionError = readableError(error, "下载更新失败，请稍后再试。")
      })
      .then(() => {
        busy.delete("download")
        renderAll()
        syncPoll()
      })
  }

  /**
   * 安装或回滚已被服务端接受后的本地状态切换。
   * @param {"install"|"rollback"} mode - 操作类型。
   * @returns {void}
   */
  function beginInstalling(mode) {
    installing = true
    installingMode = mode
    installingAt = Date.now()
    installTimedOut = false
    if (appDoc) appDoc.state = "installing"
    loadError = ""
    actionError = ""
    renderAll()
    syncPoll()
    if (modalOpen && el.modalClose) el.modalClose.focus()
  }

  /**
   * 打开确认框并安装程序更新。
   * @param {Element} [trigger] - 触发按钮。
   * @returns {void}
   */
  function applyAppUpdate(trigger) {
    if (!appDoc || !appDoc.release || !canInstallApp(appDoc, localValue)) return
    const release = appDoc.release
    const destructive = release.destructive === true
    openDialog({
      danger: destructive,
      trigger,
      title: destructive ? "这次更新是破坏性更新" : "安装 " + release.version,
      lede: "程序会从 " + (appDoc.currentVersion || "当前版本") + " 更新到 "
        + release.version + "。安装前会备份当前版本。",
      note: "安装期间服务会重启，页面会短暂断开。",
      confirmLabel: destructive ? "仍要安装" : "确认安装",
      action: () => requestJSON("/api/update/app/install", {
        method: "POST",
        body: JSON.stringify({ confirm: release.version }),
      }),
      onDone: () => beginInstalling("install"),
    })
  }

  /**
   * 用已下载的同版本包重新安装（安装失败或程序文件损坏时的修复入口）。
   * @param {Element} [trigger] - 触发按钮。
   * @returns {void}
   */
  function applyAppReinstall(trigger) {
    if (!appDoc || !appDoc.release || !canReinstallApp(appDoc)) return
    const version = appDoc.release.version
    openDialog({
      danger: false,
      trigger,
      title: "重新安装 " + version,
      lede: "会用已下载的 " + version + " 程序包覆盖当前安装，安装前会备份当前版本。",
      note: "安装期间服务会重启，页面会短暂断开。",
      confirmLabel: "确认重新安装",
      action: () => requestJSON("/api/update/app/install", {
        method: "POST",
        body: JSON.stringify({ confirm: version }),
      }),
      onDone: () => beginInstalling("install"),
    })
  }

  /**
   * 打开确认框并回滚程序版本。
   * @param {Element} [trigger] - 触发按钮。
   * @returns {void}
   */
  function applyAppRollback(trigger) {
    if (!appDoc || !canRollbackApp(appDoc)) return
    const backup = appDoc.backup
    openDialog({
      danger: false,
      trigger,
      title: "回滚程序版本",
      lede: "程序会从 " + (appDoc.currentVersion || "当前版本") + " 切回 "
        + (backup.version || "上一版") + "。",
      note: "回滚后服务会重启，页面会短暂断开。",
      confirmLabel: "确认回滚",
      action: () => requestJSON("/api/update/app/rollback", {
        method: "POST",
        body: JSON.stringify({ confirm: "rollback" }),
      }),
      onDone: () => beginInstalling("rollback"),
    })
  }

  /**
   * 打开确认框。
   * @param {{danger?: boolean, title: string, lede?: string, note?: string,
   *   confirmLabel?: string, trigger?: Element, action: () => Promise<unknown>,
   *   onDone?: () => void}} config - 对话框内容与提交动作。
   * @returns {void}
   */
  function openDialog(config) {
    if (!el.dialog) return
    dialogConfig = config
    dialogTrigger = config.trigger || document.activeElement
    el.dialogTitle.textContent = config.title
    el.dialog.classList.toggle("is-danger", config.danger === true)
    el.dialogLede.textContent = config.lede || ""
    el.dialogNote.textContent = config.note || ""
    el.dialogNote.hidden = !config.note
    showError(el.dialogError, "")
    el.dialogConfirm.className = "btn " + (config.danger === true ? "btn-danger" : "btn-solid")
    el.dialogConfirm.textContent = config.confirmLabel || "确认"
    el.dialogConfirm.disabled = false
    el.dialogCancel.disabled = false
    el.dialogScrim.hidden = false
    el.dialog.hidden = false
    lockBody(true)
    window.setTimeout(() => el.dialogCancel.focus(), 20)
  }

  /**
   * 关闭确认框。
   * @param {boolean} returnFocus - 是否把焦点还给触发按钮。
   * @returns {void}
   */
  function closeDialog(returnFocus) {
    if (!el.dialog || el.dialog.hidden) return
    el.dialog.hidden = true
    el.dialogScrim.hidden = true
    showError(el.dialogError, "")
    dialogConfig = null
    if (!modalOpen && !settingsOpen()) lockBody(false)
    if (returnFocus) {
      const target = dialogTrigger
      dialogTrigger = null
      if (target && target.focus) target.focus()
    }
  }

  /**
   * 提交确认框的动作；失败信息留在框内。
   * @returns {void}
   */
  function submitDialog() {
    const config = dialogConfig
    if (!config || typeof config.action !== "function") return
    const label = el.dialogConfirm.textContent
    el.dialogConfirm.disabled = true
    el.dialogCancel.disabled = true
    el.dialogConfirm.textContent = "处理中…"
    showError(el.dialogError, "")
    Promise.resolve()
      .then(() => config.action())
      .then((result) => {
        closeDialog(false)
        if (typeof config.onDone === "function") config.onDone(result)
      })
      .catch((error) => {
        el.dialogConfirm.disabled = false
        el.dialogCancel.disabled = false
        el.dialogConfirm.textContent = label
        showError(el.dialogError, readableError(error, "操作失败，请稍后再试。"))
      })
  }

  /**
   * 主按钮：未下载时开始下载，已下载时进入安装确认。
   * @param {Element} trigger - 按钮。
   * @returns {void}
   */
  function primaryAction(trigger) {
    const action = appUpdateAction(appDoc, localValue)
    if (action.mode === "install") applyAppUpdate(trigger)
    else if (action.mode === "reinstall") applyAppReinstall(trigger)
    else if (action.mode === "download") downloadApp()
  }

  /**
   * 轮询程序状态：下载中 800ms，安装中 2s；弹窗与设置更新页都关闭即停。
   * @returns {void}
   */
  function syncPoll() {
    window.clearTimeout(pollTimer)
    pollTimer = 0
    if (!modalOpen && !settingsVisible()) return
    if (installingNow()) {
      const since = installingSince()
      if (!installTimedOut && since > 0 && Date.now() - since > INSTALL_WAIT_MS) {
        // 只标记超时并继续轮询,不改状态:服务恢复后同一页能自动回到正常。
        installTimedOut = true
        actionError = INSTALL_TIMEOUT_TEXT
        renderAll()
      }
      pollTimer = window.setTimeout(pollApp, INSTALL_POLL_MS)
      return
    }
    installTimedOut = false
    if (downloadingNow()) {
      pollTimer = window.setTimeout(pollApp, DOWNLOAD_POLL_MS)
    }
  }

  /**
   * 拉一次程序状态；安装期间服务断开不算错误。
   * @returns {void}
   */
  function pollApp() {
    pollTimer = 0
    if ((!modalOpen && !settingsVisible()) || pollBusy) return
    pollBusy = true
    const wasDownloading = downloadingNow()
    requestJSON("/api/update/app")
      .then((doc) => {
        const next = parseAppUpdate(doc)
        appDoc = next
        loadError = ""
        if (installing && Date.now() - installingAt > INSTALL_SETTLE_MS
          && next.state !== "installing") {
          installing = false
          const result = next.lastResult
          if (result && result.ok) {
            toast("程序已更新到 " + (next.currentVersion || result.version || "新版本") + "。")
          } else {
            toast("服务已恢复，请确认当前版本。")
          }
        }
        if (next.state !== "installing") {
          installTimedOut = false
          if (actionError === INSTALL_TIMEOUT_TEXT) actionError = ""
        }
        if (wasDownloading && next.download.state === "downloaded") {
          toast("更新已下载，可以安装。")
        }
        renderAll()
      })
      .catch(() => {
        if (!installing) {
          loadError = "读取更新状态失败，稍后会自动重试。"
          renderAll()
        }
      })
      .then(() => {
        pollBusy = false
        syncPoll()
      })
  }

  /**
   * 打开更新弹窗。
   * @param {Element} [trigger] - 打开弹窗的按钮。
   * @returns {void}
   */
  function open(trigger) {
    if (!updatePending() || modalOpen) return
    modalOpen = true
    modalTrigger = trigger || document.activeElement
    el.modal.hidden = false
    if (el.modalScrim) el.modalScrim.hidden = false
    lockBody(true)
    renderModal()
    syncUpdateBadge()
    readLocal().then(() => {
      if (!modalOpen) return
      renderAll()
      maybeAutoCheck()
    })
    loadApp().then(() => {
      if (modalOpen) syncPoll()
    })
    window.setTimeout(() => { if (modalOpen && el.modalClose) el.modalClose.focus() }, 30)
  }

  /**
   * 关闭更新弹窗。
   * @param {boolean} [returnFocus] - 是否把焦点还给打开按钮。
   * @returns {void}
   */
  function close(returnFocus) {
    if (!modalOpen) return
    modalOpen = false
    el.modal.hidden = true
    if (el.modalScrim) el.modalScrim.hidden = true
    showError(el.modalError, "")
    syncUpdateBadge()
    window.clearTimeout(pollTimer)
    pollTimer = 0
    if (!el.dialog || el.dialog.hidden) {
      if (!settingsOpen()) lockBody(false)
    }
    if (returnFocus) {
      const target = modalTrigger
      const visible = target && typeof target.getClientRects === "function"
        && target.getClientRects().length > 0
      if (visible && target.focus) target.focus()
      else if (el.badgeBtn && !el.badgeBtn.hidden) el.badgeBtn.focus()
    }
    modalTrigger = null
    syncPoll()
  }

  /**
   * 设置页切到更新分区时手动刷新。
   * @returns {void}
   */
  function refresh() {
    if (!modalOpen && !settingsVisible()) return
    renderAll()
    loadApp().then(() => {
      maybeAutoCheck()
      syncPoll()
    })
  }

  el.badgeBtn.addEventListener("click", () => {
    if (modalOpen) close(true)
    else open(el.badgeBtn)
  })
  if (el.modalScrim) el.modalScrim.addEventListener("click", () => close(true))
  if (el.modalClose) el.modalClose.addEventListener("click", () => close(true))
  if (el.modalLater) el.modalLater.addEventListener("click", () => close(true))
  if (el.modalAction) {
    el.modalAction.addEventListener("click", () => primaryAction(el.modalAction))
  }
  if (el.settingsCheck) el.settingsCheck.addEventListener("click", checkApp)
  if (el.settingsAction) {
    el.settingsAction.addEventListener("click", () => primaryAction(el.settingsAction))
  }
  if (el.settingsRollback) {
    el.settingsRollback.addEventListener("click", () => applyAppRollback(el.settingsRollback))
  }
  if (el.dialogCancel) el.dialogCancel.addEventListener("click", () => closeDialog(true))
  if (el.dialogScrim) el.dialogScrim.addEventListener("click", () => closeDialog(true))
  if (el.dialogConfirm) el.dialogConfirm.addEventListener("click", submitDialog)

  el.modal.addEventListener("keydown", (event) => {
    if (event.key !== "Tab" || (el.dialog && !el.dialog.hidden)) return
    trapTab(el.modal, event)
  })
  if (el.dialog) {
    el.dialog.addEventListener("keydown", (event) => {
      if (event.key === "Tab") trapTab(el.dialog, event)
    })
  }

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return
    if (el.dialog && !el.dialog.hidden) {
      event.preventDefault()
      closeDialog(true)
      return
    }
    if (modalOpen) {
      event.preventDefault()
      close(true)
    }
  })

  // 启动时读一次状态：服务端若已配置更新源，会在启动时后台检查 GitHub。
  // 页面只在本机读取程序更新，免得局域网设备收到 403 噪声。
  readLocal().then((local) => {
    if (!local) return
    loadApp().then(scheduleStartupPoll)
  })

  return { open, close, refresh }
}
