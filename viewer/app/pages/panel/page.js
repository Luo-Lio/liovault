import {
  createPairing, downloadDiagnostics, fetchAuthStatus, fetchDevices, fetchLogTail,
  fetchPairing, fetchPanelInfo, fetchStats, fetchTaskLog, fetchTasks, formatBytes,
  formatUptime, groupTasksForPanel, logoutSession, MIN_PASSWORD_LENGTH, revokeDevice,
  saveLanEnabled, setAccessPassword, summarizeLibrary,
} from "../../core/panel.js"
import { cancelTask } from "../../core/downloads.js"

const THEME_KEY = "cg-theme"
const MOTION_KEY = "cg-motion"
const LOG_LIMIT = 200
const LOG_POLL_MS = 3000
const INFO_POLL_MS = 5000
const AUTH_POLL_MS = 15000
const TASKS_POLL_MS = 5000
const STATS_POLL_MS = 15000
const TASK_TERMINAL_LIMIT = 5
const TASK_ACTIVE = new Set(["pending", "running"])
const TASK_LABELS = {
  pending: "等待中",
  running: "下载中",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
}
const COUNT_FORMAT = new Intl.NumberFormat("zh-CN")
const TIME_FORMAT = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit" })
const DEVICE_TIME_FORMAT = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
})

/**
 * 读取 localStorage；隐私模式下静默返回 null。
 * @param {string} key - 键名。
 * @returns {string|null} 值。
 */
function readStore(key) {
  try { return window.localStorage.getItem(key) } catch { return null }
}

/**
 * 写入 localStorage；隐私模式下静默失败。
 * @param {string} key - 键名。
 * @param {string} value - 值。
 */
function writeStore(key, value) {
  try { window.localStorage.setItem(key, value) } catch { /* 隐私模式下不保存 */ }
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
  if (/failed to fetch|networkerror|fetch failed/i.test(message)) {
    return "无法连接服务，请确认服务仍在运行"
  }
  return message
}

/**
 * 把 ISO 时间格式成本地时分；无法解析时返回空串。
 * @param {unknown} value - ISO 时间。
 * @returns {string} 如 `14:02`。
 */
function formatClock(value) {
  if (typeof value !== "string" || !value) return ""
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ""
  return TIME_FORMAT.format(date)
}

/**
 * 把 ISO 时间格式成月日与时分；无法解析时返回空串。
 * @param {unknown} value - ISO 时间。
 * @returns {string} 如 `11/11 14:02`。
 */
function formatStamp(value) {
  if (typeof value !== "string" || !value) return ""
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ""
  return DEVICE_TIME_FORMAT.format(date)
}

/**
 * 拼出任务的终态说明。
 * @param {object} task - 任务快照。
 * @returns {string} 如 `完成于 14:02`。
 */
function terminalMeta(task) {
  const clock = formatClock(task.ended_at || task.started_at)
  const label = task.state === "done"
    ? "完成"
    : task.state === "failed"
      ? "失败"
      : task.state === "cancelled"
        ? "取消"
        : (TASK_LABELS[task.state] || task.state)
  return clock ? label + "于 " + clock : label
}

/**
 * 提取任务进度，缺字段时返回等待态而不是伪造 0/0。
 * @param {object} task - 任务快照。
 * @returns {{done: number|null, total: number|null, pct: number|null, text: string}} 进度。
 */
function progressInfo(task) {
  const progress = task.progress && typeof task.progress === "object" ? task.progress : null
  const done = progress && Number.isFinite(progress.done) ? progress.done : null
  const total = progress && Number.isFinite(progress.total) ? progress.total : null
  const pct = progress && Number.isFinite(progress.percent)
    ? Math.min(100, Math.max(0, Math.round(progress.percent)))
    : (done !== null && total !== null && total > 0
      ? Math.min(100, Math.round((done / total) * 100))
      : null)
  const phase = progress && typeof progress.phase === "string" && progress.phase
    ? "[" + progress.phase + "] "
    : ""
  const message = progress && typeof progress.message === "string" && progress.message
    ? " " + progress.message
    : ""
  let text = "等待进度"
  if (done !== null && total !== null && total > 0) text = phase + done + "/" + total + message
  else if (message) text = phase + message.trim()
  return { done, total, pct, text }
}

/**
 * 拼任务签名，轮询结果没变化时避免重绘与焦点丢失。
 * @param {object[]} tasks - 任务快照。
 * @returns {string} 签名。
 */
function taskSignature(tasks) {
  return tasks.map((task) => {
    const progress = task.progress || {}
    return [
      task.id, task.state, progress.phase, progress.done, progress.total,
      progress.message, task.error, task.ended_at,
    ].join("\u0001")
  }).join("\u0002")
}

/**
 * 装配控制面板页面；所有 DOM 访问都在这里发生。
 */
function boot() {
  const root = document.documentElement
  const el = (id) => document.getElementById(id)
  const themeBtn = el("themeBtn")
  const toastEl = el("toast")

  /**
   * 只在文本变化时写入，避免轮询反复触发 live region 播报。
   * @param {HTMLElement} node - 目标节点。
   * @param {string} text - 新文本。
   */
  function setText(node, text) {
    if (node.textContent !== text) node.textContent = text
  }

  const state = {
    info: null,
    infoError: "",
    tasks: [],
    tasksError: "",
    tasksLoaded: false,
    taskNames: new Map(),
    namesKey: "",
    taskKey: null,
    taskSeq: 0,
    stats: null,
    statsError: "",
    statsSeq: 0,
    infoSeq: 0,
    logSeq: 0,
    logPaused: false,
    logFollow: true,
    logLines: [],
    logFile: "liovault.log",
    logError: "",
    logRenderedKey: null,
    qrTarget: "",
    lanBusy: false,
    diagnosticsBusy: false,
    auth: null,
    authError: "",
    authSeq: 0,
    authDetailLoaded: false,
    passwordBusy: false,
    pairingBusy: false,
    pairingSeq: 0,
    pairingCode: "",
    pairingDeadline: 0,
    pairingTimer: null,
    deviceSeq: 0,
    logoutBusy: false,
    uptimeBase: 0,
    uptimeAt: 0,
    openLogs: new Set(),
    logCache: new Map(),
  }

  /* ---------- theme / motion ---------- */
  let themeTimer = null
  let toastTimer = null
  let toastHide = null

  /**
   * 应用明暗主题并同步按钮与浏览器色。
   * @param {"dark"|"light"} theme - 主题。
   */
  function applyTheme(theme) {
    const isLight = theme === "light"
    root.setAttribute("data-theme", isLight ? "light" : "dark")
    themeBtn.setAttribute("aria-pressed", String(isLight))
    themeBtn.setAttribute("aria-label", isLight ? "切换到深色" : "切换到浅色")
    const schemeMeta = document.querySelector('meta[name="color-scheme"]')
    if (schemeMeta) schemeMeta.setAttribute("content", isLight ? "light" : "dark")
    const colorMeta = document.querySelector('meta[name="theme-color"]')
    if (colorMeta) colorMeta.setAttribute("content", isLight ? "#f2f2ef" : "#0b0b0c")
  }

  /**
   * 初始主题：用户选过就照做，没选过跟随系统。
   * @returns {"dark"|"light"} 主题。
   */
  function initialTheme() {
    const stored = readStore(THEME_KEY)
    if (stored === "light" || stored === "dark") return stored
    const query = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null
    return query && query.matches ? "light" : "dark"
  }

  applyTheme(initialTheme())
  root.setAttribute("data-motion", readStore(MOTION_KEY) === "off" ? "off" : "on")

  themeBtn.addEventListener("click", () => {
    const next = root.getAttribute("data-theme") === "light" ? "dark" : "light"
    const reduce = root.getAttribute("data-motion") === "off" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    if (!reduce) {
      root.classList.add("is-theming")
      window.clearTimeout(themeTimer)
      themeTimer = window.setTimeout(() => root.classList.remove("is-theming"), 480)
    }
    applyTheme(next)
    writeStore(THEME_KEY, next)
  })

  const lightScheme = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null
  if (lightScheme) {
    const onSchemeChange = (event) => {
      if (!readStore(THEME_KEY)) applyTheme(event.matches ? "light" : "dark")
    }
    if (typeof lightScheme.addEventListener === "function") lightScheme.addEventListener("change", onSchemeChange)
    else if (typeof lightScheme.addListener === "function") lightScheme.addListener(onSchemeChange)
  }

  /* ---------- toast ---------- */
  /**
   * 显示一条短提示。
   * @param {string} message - 提示文本。
   */
  function toast(message) {
    window.clearTimeout(toastTimer)
    window.clearTimeout(toastHide)
    toastEl.textContent = message
    toastEl.hidden = false
    window.requestAnimationFrame(() => toastEl.classList.add("is-on"))
    toastTimer = window.setTimeout(() => {
      toastEl.classList.remove("is-on")
      toastHide = window.setTimeout(() => { toastEl.hidden = true }, 220)
    }, 2800)
  }

  /* ---------- copy ---------- */
  /**
   * 复制文本；剪贴板 API 不可用时退回 execCommand。
   * @param {string} text - 要复制的文本。
   * @returns {Promise<boolean>} 是否复制成功。
   */
  async function copyText(text) {
    if (!text) return false
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(text)
        return true
      }
    } catch { /* 继续走兼容路径 */ }
    try {
      const area = document.createElement("textarea")
      area.value = text
      area.setAttribute("readonly", "")
      area.className = "copy-shuttle"
      document.body.appendChild(area)
      area.select()
      const ok = document.execCommand("copy")
      area.remove()
      return ok
    } catch {
      return false
    }
  }

  /**
   * 复制地址并提示结果。
   * @param {string} text - 地址。
   */
  async function copyAddress(text) {
    const ok = await copyText(text)
    toast(ok ? "地址已复制" : "复制失败，请手动选中地址")
  }

  /* ---------- panel info ---------- */
  /**
   * 更新运行时长显示；轮询间隙按本地时钟继续走。
   */
  function renderUptime() {
    if (!state.info) {
      el("statusUptime").textContent = "—"
      return
    }
    const elapsed = state.uptimeBase + (Date.now() - state.uptimeAt) / 1000
    el("statusUptime").textContent = formatUptime(elapsed)
  }

  /**
   * 显示或清除面板信息错误。
   * @param {string} message - 错误文案。
   */
  function showInfoError(message) {
    const box = el("statusError")
    setText(box, message)
    box.hidden = !message
  }

  /**
   * 渲染访问地址、二维码与局域网列表。
   * @param {object|null} info - 面板信息。
   */
  function renderAccess(info) {
    const primary = info && info.urls.length ? info.urls[0] : ""
    setText(el("primaryUrl"), primary || "地址未知")
    el("copyUrl").disabled = !primary
    setText(el("accessHint"), info
      ? (info.lanEnabled ? "局域网可访问" : "仅本机可访问")
      : "地址不可用")

    const list = el("lanUrls")
    list.textContent = ""
    const extra = info && info.lanEnabled ? info.urls.slice(1) : []
    list.hidden = extra.length === 0
    el("lanNote").hidden = extra.length === 0
    for (const url of extra) {
      const row = document.createElement("li")
      const code = document.createElement("code")
      code.textContent = url
      const button = document.createElement("button")
      button.type = "button"
      button.className = "link-copy"
      button.textContent = "复制"
      button.setAttribute("aria-label", "复制局域网地址 " + url)
      button.addEventListener("click", () => { copyAddress(url) })
      row.append(code, button)
      list.appendChild(row)
    }

    renderQr(primary)
    if (state.pairingCode) setText(el("pairingHint"), pairingHintText())
  }

  /**
   * 加载二维码；失败时退回地址文本，不抛异常。
   * @param {string} primary - 二维码目标地址。
   */
  function renderQr(primary) {
    const image = el("qrImage")
    const fallback = el("qrFallback")
    if (!primary) {
      state.qrTarget = ""
      image.hidden = true
      image.removeAttribute("src")
      fallback.hidden = false
      fallback.textContent = "地址未知，无法生成二维码。"
      return
    }
    if (state.qrTarget === primary) return
    state.qrTarget = primary
    image.hidden = true
    fallback.hidden = false
    fallback.textContent = "二维码生成中…"
    image.onload = () => {
      image.hidden = false
      fallback.hidden = true
    }
    image.onerror = () => {
      image.hidden = true
      fallback.hidden = false
      fallback.textContent = "二维码不可用，可手动输入上方地址。"
    }
    image.src = "/api/panel/qr.svg?target=" + encodeURIComponent(primary)
  }

  /**
   * 更新局域网开关与只读连接信息。
   * @param {object|null} info - 面板信息。
   */
  function renderSettings(info) {
    setText(el("settingPort"), info ? String(info.port) : "—")
    if (!info) {
      setText(el("settingBind"), "—")
      setText(el("lanStatus"), "等待服务信息…")
    } else {
      setText(el("settingBind"), info.lanEnabled
        ? (info.lanAddress === "0.0.0.0" ? "0.0.0.0（全部网卡）" : info.lanAddress)
        : "127.0.0.1（仅本机）")
      if (!state.lanBusy) {
        setText(el("lanStatus"), info.lanEnabled
          ? "局域网已开启，同一网络下的设备可以访问片库。"
          : "局域网已关闭，只有本机能访问。")
      }
    }
    if (!state.lanBusy) setLanSwitch(info ? info.lanEnabled : false)
    el("lanSwitch").disabled = !info || state.lanBusy
  }

  /**
   * 设置开关的视觉状态。
   * @param {boolean} on - 是否开启。
   */
  function setLanSwitch(on) {
    el("lanSwitch").setAttribute("aria-checked", String(Boolean(on)))
  }

  /**
   * 渲染状态头与连接区。
   */
  function renderInfo() {
    const info = state.info
    if (info) {
      el("statusPort").textContent = String(info.port)
      el("statusClients").textContent = String(info.lanClients)
      el("statusVersion").textContent = "LioVault " + info.version
      state.uptimeBase = info.uptimeSeconds
      state.uptimeAt = Date.now()
      renderUptime()
    } else {
      el("statusPort").textContent = "—"
      el("statusClients").textContent = "—"
      el("statusVersion").textContent = "LioVault"
      el("statusUptime").textContent = "—"
    }
    renderAccess(info)
    renderSettings(info)
  }

  /**
   * 拉取面板信息；失败时保留上一次成功的数据并显示错误。
   */
  async function refreshInfo() {
    const seq = ++state.infoSeq
    try {
      const info = await fetchPanelInfo()
      if (seq !== state.infoSeq) return
      state.info = info
      state.infoError = ""
      showInfoError("")
      renderInfo()
    } catch (error) {
      if (seq !== state.infoSeq) return
      state.infoError = readableError(error, "面板信息读取失败")
      showInfoError(state.infoError)
      renderInfo()
    }
  }

  el("copyUrl").addEventListener("click", () => {
    const primary = state.info && state.info.urls.length ? state.info.urls[0] : ""
    if (primary) copyAddress(primary)
  })

  el("lanSwitch").addEventListener("click", async () => {
    if (state.lanBusy || !state.info) return
    const next = el("lanSwitch").getAttribute("aria-checked") !== "true"
    state.lanBusy = true
    setLanSwitch(next)
    el("lanSwitch").disabled = true
    setText(el("lanStatus"), next ? "正在开启局域网访问…" : "正在关闭局域网访问…")
    try {
      const doc = await saveLanEnabled(next)
      const applied = typeof doc.lanEnabled === "boolean" ? doc.lanEnabled : next
      if (state.info) state.info = { ...state.info, lanEnabled: applied }
      state.lanBusy = false
      renderSettings(state.info)
      toast(applied ? "局域网访问已开启" : "局域网访问已关闭")
      await refreshInfo()
    } catch (error) {
      state.lanBusy = false
      setLanSwitch(!next)
      renderSettings(state.info)
      const message = readableError(error, "设置保存失败")
      setText(el("lanStatus"), message)
      toast(message)
    }
  })

  /* ---------- access control ---------- */
  /**
   * 写入状态文案并切换色调；不传色调时清掉。
   * @param {HTMLElement} node - 状态节点。
   * @param {string} message - 文案。
   * @param {"ok"|"error"|""} [tone] - 色调。
   */
  function setNote(node, message, tone) {
    setText(node, message)
    if (tone) node.dataset.tone = tone
    else node.removeAttribute("data-tone")
  }

  /**
   * 配对提示：手机要打开的地址加 /login。
   * @returns {string} 提示文案。
   */
  function pairingHintText() {
    const base = state.info && state.info.urls.length
      ? state.info.urls[0].replace(/\/+$/u, "")
      : ""
    return base
      ? "在手机浏览器打开 " + base + "/login，输入这串配对码。"
      : "在手机浏览器打开局域网地址，进入 /login 输入这串配对码。"
  }

  /**
   * 剩余时间的口语写法。
   * @param {number} deadline - 到期时间戳（毫秒）。
   * @returns {string} 如 `9 分 41 秒`。
   */
  function pairingLeft(deadline) {
    const total = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
    const minutes = Math.floor(total / 60)
    const seconds = total % 60
    return minutes > 0 ? minutes + " 分 " + seconds + " 秒" : seconds + " 秒"
  }

  /**
   * 停掉配对码倒计时。
   */
  function stopPairingTimer() {
    if (state.pairingTimer === null) return
    window.clearInterval(state.pairingTimer)
    state.pairingTimer = null
  }

  /**
   * 收起配对码；过期与重新生成都走这里。
   */
  function hidePairing() {
    stopPairingTimer()
    state.pairingCode = ""
    state.pairingDeadline = 0
    el("pairingBox").hidden = true
    setText(el("pairingCode"), "—")
    setText(el("pairingExpiry"), "—")
  }

  /**
   * 刷新倒计时；过期后自动收起并提示重新生成。
   */
  function tickPairing() {
    if (!state.pairingDeadline) return
    if (Date.now() >= state.pairingDeadline) {
      hidePairing()
      setNote(el("pairingStatus"), "配对码已过期，请重新生成。", "error")
      updatePairingButton()
      return
    }
    setText(el("pairingExpiry"),
      "有效期至 " + TIME_FORMAT.format(new Date(state.pairingDeadline)) +
      "，剩余 " + pairingLeft(state.pairingDeadline))
  }

  /**
   * 按钮文案跟着是否已有配对码走。
   */
  function updatePairingButton() {
    const button = el("pairingCreate")
    button.textContent = state.pairingCode ? "重新生成配对码" : "生成配对码"
    button.disabled = state.pairingBusy || !(state.auth && state.auth.authenticated)
  }

  /**
   * 渲染一条待用配对码。
   * @param {{code: string, expiresAt: string}|null} pairing - 配对码。
   */
  function renderPairing(pairing) {
    if (!pairing) {
      hidePairing()
      updatePairingButton()
      return
    }
    const deadline = Date.parse(pairing.expiresAt)
    if (Number.isNaN(deadline) || deadline <= Date.now()) {
      hidePairing()
      updatePairingButton()
      return
    }
    state.pairingCode = pairing.code
    state.pairingDeadline = deadline
    setText(el("pairingCode"), pairing.code)
    el("pairingBox").hidden = false
    setText(el("pairingHint"), pairingHintText())
    stopPairingTimer()
    tickPairing()
    state.pairingTimer = window.setInterval(tickPairing, 1000)
    updatePairingButton()
  }

  /**
   * 渲染设备列表；撤销按钮按设备逐个绑定。
   * @param {Array<object>} devices - 已配对设备。
   */
  function renderDevices(devices) {
    const list = el("deviceList")
    const empty = el("deviceEmpty")
    list.textContent = ""
    if (!devices.length) {
      empty.hidden = false
      setText(empty, "还没有已配对的设备")
      return
    }
    empty.hidden = true
    const fragment = document.createDocumentFragment()
    for (const device of devices) {
      const row = document.createElement("li")
      row.className = "device-row"

      const text = document.createElement("div")
      text.className = "device-text"
      const name = document.createElement("span")
      name.className = "device-name"
      name.textContent = device.name
      const meta = document.createElement("span")
      meta.className = "device-meta"
      const lastUsed = formatStamp(device.lastUsedAt)
      meta.textContent = lastUsed ? "最近使用 " + lastUsed : "尚未使用"
      text.append(name, meta)

      const revoke = document.createElement("button")
      revoke.type = "button"
      revoke.className = "btn btn-ghost device-revoke"
      revoke.textContent = "撤销"
      revoke.setAttribute("aria-label", "撤销 " + device.name + " 的访问权限")
      revoke.addEventListener("click", () => { revokeAccess(device, revoke) })

      row.append(text, revoke)
      fragment.appendChild(row)
    }
    list.appendChild(fragment)
  }

  /**
   * 渲染身份摘要与各表单的可用状态。
   */
  function renderAuth() {
    const auth = state.auth
    const canManage = Boolean(auth && auth.authenticated)
    const summary = el("authSummary")
    if (state.authError) setText(summary, state.authError)
    else if (!auth) setText(summary, "正在读取…")
    else {
      setText(summary, (auth.local ? "本机访问" : "已认证浏览") +
        "，已配对 " + auth.deviceCount + " 台设备")
    }

    setText(el("passwordState"), !auth
      ? "正在读取…"
      : auth.passwordSet
        ? "已设置。局域网设备可以用访问密码登录。"
        : "未设置。局域网设备只能先用配对码登录。")

    for (const id of ["passwordNew", "passwordConfirm"]) el(id).disabled = !canManage
    if (!state.passwordBusy) {
      el("passwordSave").disabled = !canManage
      el("passwordSave").textContent = auth && auth.passwordSet ? "修改密码" : "设置密码"
    }
    if (!state.logoutBusy) {
      el("logoutBtn").disabled = !canManage
      el("logoutBtn").textContent = "退出登录"
    }
    setText(el("sessionHint"), auth
      ? (auth.local
        ? "本机回环始终直接放行。这里退出不会影响本机继续使用。"
        : "局域网设备退出后需要重新登录。")
      : "正在读取会话…")
    updatePairingButton()

    if (!canManage) {
      el("deviceList").textContent = ""
      el("deviceEmpty").hidden = false
      setText(el("deviceEmpty"), "需要登录后才能查看设备")
    }
  }

  /**
   * 拉取身份状态；设备数变化时顺带刷新设备与配对码。
   */
  async function refreshAuth() {
    const seq = ++state.authSeq
    try {
      const status = await fetchAuthStatus()
      if (seq !== state.authSeq) return
      const previous = state.auth
      state.auth = status
      state.authError = ""
      renderAuth()
      if (!status.authenticated) {
        hidePairing()
        updatePairingButton()
        return
      }
      if (!previous || previous.deviceCount !== status.deviceCount || !state.authDetailLoaded) {
        state.authDetailLoaded = true
        refreshDevices()
        refreshPairing()
      }
    } catch (error) {
      if (seq !== state.authSeq) return
      state.authError = readableError(error, "身份状态读取失败")
      renderAuth()
    }
  }

  /**
   * 拉取已配对设备；轮询回来的旧结果会被序号丢掉。
   */
  async function refreshDevices() {
    const seq = ++state.deviceSeq
    try {
      const devices = await fetchDevices()
      if (seq !== state.deviceSeq) return
      renderDevices(devices)
    } catch (error) {
      if (seq !== state.deviceSeq) return
      el("deviceList").textContent = ""
      el("deviceEmpty").hidden = false
      setText(el("deviceEmpty"), readableError(error, "设备列表读取失败"))
    }
  }

  /**
   * 拉取待用配对码；没有时静默收起。
   */
  async function refreshPairing() {
    const seq = ++state.pairingSeq
    try {
      const pairing = await fetchPairing()
      if (seq !== state.pairingSeq) return
      renderPairing(pairing)
    } catch (error) {
      if (seq !== state.pairingSeq) return
      hidePairing()
      setNote(el("pairingStatus"), readableError(error, "配对码读取失败"), "error")
    }
  }

  /**
   * 撤销一台设备；成功后就地刷新列表与摘要。
   * @param {object} device - 设备记录。
   * @param {HTMLButtonElement} button - 撤销按钮。
   */
  async function revokeAccess(device, button) {
    if (!window.confirm("确定撤销「" + device.name + "」？这台设备需要重新登录。")) return
    button.disabled = true
    button.textContent = "撤销中…"
    try {
      await revokeDevice(device.id)
      toast("已撤销「" + device.name + "」")
      await refreshDevices()
      await refreshAuth()
    } catch (error) {
      button.disabled = false
      button.textContent = "撤销"
      toast(readableError(error, "撤销失败"))
    }
  }

  el("passwordForm").addEventListener("submit", async (event) => {
    event.preventDefault()
    if (state.passwordBusy) return
    const password = el("passwordNew").value
    if (password.length < MIN_PASSWORD_LENGTH) {
      setNote(el("passwordStatus"), "密码至少 " + MIN_PASSWORD_LENGTH + " 位", "error")
      el("passwordNew").focus()
      return
    }
    if (password !== el("passwordConfirm").value) {
      setNote(el("passwordStatus"), "两次输入的密码不一致", "error")
      el("passwordConfirm").focus()
      return
    }
    state.passwordBusy = true
    const button = el("passwordSave")
    button.disabled = true
    button.textContent = "正在保存…"
    setNote(el("passwordStatus"), "正在保存…", "")
    try {
      const hadPassword = Boolean(state.auth && state.auth.passwordSet)
      await setAccessPassword(password)
      el("passwordNew").value = ""
      el("passwordConfirm").value = ""
      setNote(el("passwordStatus"), hadPassword
        ? "访问密码已更新"
        : "访问密码已设置，局域网设备可以用它登录。", "ok")
      await refreshAuth()
    } catch (error) {
      setNote(el("passwordStatus"), readableError(error, "密码保存失败"), "error")
    } finally {
      state.passwordBusy = false
      button.disabled = false
      button.textContent = state.auth && state.auth.passwordSet ? "修改密码" : "设置密码"
    }
  })

  el("pairingCreate").addEventListener("click", async () => {
    if (state.pairingBusy) return
    state.pairingBusy = true
    state.pairingSeq += 1
    const button = el("pairingCreate")
    button.disabled = true
    button.textContent = "正在生成…"
    setNote(el("pairingStatus"), "", "")
    try {
      const pairing = await createPairing({ label: "控制面板" })
      renderPairing(pairing)
      setNote(el("pairingStatus"), "配对码已生成，10 分钟内有效。", "ok")
    } catch (error) {
      setNote(el("pairingStatus"), readableError(error, "配对码生成失败"), "error")
    } finally {
      state.pairingBusy = false
      updatePairingButton()
    }
  })

  el("pairingCopy").addEventListener("click", async () => {
    if (!state.pairingCode) return
    const ok = await copyText(state.pairingCode)
    toast(ok ? "配对码已复制" : "复制失败，请手动输入配对码")
  })

  el("logoutBtn").addEventListener("click", async () => {
    if (state.logoutBusy) return
    state.logoutBusy = true
    const button = el("logoutBtn")
    button.disabled = true
    button.textContent = "正在退出…"
    try {
      await logoutSession()
      const local = Boolean(state.auth && state.auth.local)
      if (!local) {
        window.location.assign("/login")
        return
      }
      setNote(el("logoutStatus"), "已退出登录", "ok")
      await refreshAuth()
    } catch (error) {
      setNote(el("logoutStatus"), readableError(error, "退出失败"), "error")
    } finally {
      state.logoutBusy = false
      button.disabled = false
      button.textContent = "退出登录"
    }
  })

  /* ---------- log ---------- */
  /**
   * 渲染日志；内容没变化时不动 DOM。
   */
  function renderLog() {
    const lines = state.logLines
    const list = el("logLines")
    const empty = el("logEmpty")
    if (state.logError) {
      setText(el("logFoot"), state.logError)
      if (!lines.length) {
        list.textContent = ""
        empty.hidden = false
        setText(empty, state.logError)
      }
      state.logRenderedKey = null
      return
    }

    const key = lines.join("\n")
    if (key === state.logRenderedKey) return
    state.logRenderedKey = key
    list.textContent = ""
    if (lines.length) {
      const fragment = document.createDocumentFragment()
      for (const line of lines) {
        const item = document.createElement("li")
        item.className = "log-line"
        if (/\bERROR\b/.test(line)) item.classList.add("is-error")
        else if (/\bWARN(?:ING)?\b/.test(line)) item.classList.add("is-warn")
        item.textContent = line
        fragment.appendChild(item)
      }
      list.appendChild(fragment)
    }
    empty.hidden = lines.length > 0
    if (!lines.length) setText(empty, "暂无日志。服务刚启动时这里还是空的。")
    setText(el("logFoot"), "最近 " + lines.length + " 行，来自 " + (state.logFile || "liovault.log"))

    if (lines.length && state.logFollow) {
      window.requestAnimationFrame(() => {
        const scroll = el("logScroll")
        scroll.scrollTop = scroll.scrollHeight
      })
    } else if (lines.length) {
      el("logJump").hidden = false
    } else {
      el("logJump").hidden = true
    }
  }

  /**
   * 拉取日志尾部；暂停时不发请求。
   */
  async function refreshLog() {
    if (state.logPaused) return
    const seq = ++state.logSeq
    try {
      const tail = await fetchLogTail({ limit: LOG_LIMIT })
      if (seq !== state.logSeq || state.logPaused) return
      state.logLines = tail.lines
      state.logFile = tail.file
      state.logError = ""
      renderLog()
    } catch (error) {
      if (seq !== state.logSeq) return
      state.logError = readableError(error, "日志读取失败")
      renderLog()
    }
  }

  el("logScroll").addEventListener("scroll", () => {
    const scroll = el("logScroll")
    const atBottom = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight <= 32
    state.logFollow = atBottom
    el("logJump").hidden = atBottom
  }, { passive: true })

  el("logJump").addEventListener("click", () => {
    state.logFollow = true
    const scroll = el("logScroll")
    scroll.scrollTop = scroll.scrollHeight
    el("logJump").hidden = true
  })

  el("logPause").addEventListener("click", () => {
    state.logPaused = !state.logPaused
    el("logPause").setAttribute("aria-pressed", String(state.logPaused))
    el("logPause").textContent = state.logPaused ? "继续" : "暂停"
    el("logState").textContent = state.logPaused ? "已暂停" : "每 3 秒刷新"
    el("logPanel").classList.toggle("is-paused", state.logPaused)
    if (!state.logPaused) refreshLog()
  })

  el("diagnosticsBtn").addEventListener("click", async () => {
    if (state.diagnosticsBusy) return
    state.diagnosticsBusy = true
    const button = el("diagnosticsBtn")
    button.disabled = true
    button.textContent = "正在打包…"
    try {
      const { blob, filename } = await downloadDiagnostics()
      const safeName = filename.replace(/[\\/:*?"<>|]/g, "_") || "liovault-diagnostics.zip"
      const url = URL.createObjectURL(blob)
      const link = document.createElement("a")
      link.href = url
      link.download = safeName
      link.hidden = true
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast("诊断包已开始下载")
    } catch (error) {
      toast(readableError(error, "诊断包导出失败"))
    } finally {
      state.diagnosticsBusy = false
      button.disabled = false
      button.textContent = "导出诊断包"
    }
  })

  /* ---------- tasks ---------- */
  /**
   * 构建一条任务行；进行中给进度与取消，终态给原因与日志入口。
   * @param {object} task - 任务快照。
   * @param {string} gameName - 游戏显示名。
   * @returns {HTMLLIElement} 任务行。
   */
  function buildTaskRow(task, gameName) {
    const active = TASK_ACTIVE.has(task.state)
    const taskId = typeof task.id === "string" ? task.id : ""
    const row = document.createElement("li")
    row.className = "task-row" + (active ? " is-active" : "")
    if (task.state === "failed") row.classList.add("is-failed")

    const top = document.createElement("div")
    top.className = "task-top"
    const stateEl = document.createElement("span")
    stateEl.className = "task-state"
    stateEl.textContent = TASK_LABELS[task.state] || task.state
    const timeEl = document.createElement("span")
    timeEl.className = "task-time"
    timeEl.textContent = active ? formatClock(task.started_at) : ""
    top.append(stateEl, timeEl)
    row.appendChild(top)

    if (active) {
      const progress = progressInfo(task)
      const desc = document.createElement("p")
      desc.className = "task-desc"
      desc.textContent = progress.text
      row.appendChild(desc)

      if (progress.pct !== null) {
        const bar = document.createElement("progress")
        bar.className = "task-bar"
        bar.max = 100
        bar.value = progress.pct
        bar.setAttribute("aria-label", gameName + " 任务进度")
        row.appendChild(bar)
      }

      const foot = document.createElement("div")
      foot.className = "task-foot"
      const text = document.createElement("span")
      text.className = "task-progress"
      text.textContent = progress.pct === null
        ? "等待进度"
        : progress.done + "/" + progress.total + "（" + progress.pct + "%）"
      foot.appendChild(text)
      if (taskId) {
        const cancel = document.createElement("button")
        cancel.type = "button"
        cancel.className = "btn btn-ghost task-cancel"
        cancel.textContent = "取消"
        cancel.dataset.taskId = taskId
        cancel.dataset.action = "cancel"
        cancel.setAttribute("aria-label", "取消" + gameName + "的任务")
        cancel.addEventListener("click", () => { cancelPanelTask(task, cancel) })
        foot.appendChild(cancel)
      }
      row.appendChild(foot)
      return row
    }

    if (typeof task.error === "string" && task.error.trim()) {
      const error = document.createElement("p")
      error.className = "task-error"
      error.textContent = task.error
      row.appendChild(error)
    }

    const foot = document.createElement("div")
    foot.className = "task-foot"
    const meta = document.createElement("span")
    meta.className = "task-progress"
    meta.textContent = terminalMeta(task)
    foot.appendChild(meta)

    if (taskId) {
      const logButton = document.createElement("button")
      logButton.type = "button"
      logButton.className = "task-link"
      logButton.textContent = "日志"
      logButton.dataset.taskId = taskId
      logButton.dataset.action = "log"
      logButton.setAttribute("aria-expanded", "false")
      logButton.setAttribute("aria-label", "查看" + gameName + "的任务日志")
      logButton.setAttribute("aria-controls", "task-log-" + taskId)
      logButton.addEventListener("click", () => { toggleTaskLog(task, logButton) })
      foot.appendChild(logButton)
    }
    row.appendChild(foot)

    if (taskId) {
      const pre = document.createElement("pre")
      pre.className = "task-log"
      pre.id = "task-log-" + taskId
      pre.hidden = true
      row.appendChild(pre)
      if (state.openLogs.has(taskId)) {
        const cached = state.logCache.get(taskId)
        const logButton = foot.querySelector(".task-link")
        logButton.setAttribute("aria-expanded", "true")
        logButton.setAttribute("aria-label", "收起" + gameName + "的任务日志")
        logButton.textContent = "收起"
        pre.hidden = false
        pre.textContent = cached
          ? (cached.length ? cached.join("\n") : "这个任务没有日志。")
          : "正在读取…"
        if (!cached) ensureTaskLog(taskId, pre)
      }
    }
    return row
  }

  /**
   * 构建一个游戏分组。
   * @param {{game: string, name: string, active: object[], terminal: object[]}} group - 分组。
   * @param {number} index - 用于生成唯一标题 id。
   * @returns {HTMLElement} 分组区块。
   */
  function buildTaskGroup(group, index) {
    const section = document.createElement("section")
    section.className = "task-group"
    const heading = document.createElement("h3")
    heading.id = "task-group-" + index
    heading.textContent = group.name
    const count = document.createElement("span")
    count.className = "task-group-count"
    count.textContent = String(group.active.length + group.terminal.length) + " 条"
    heading.appendChild(count)
    section.setAttribute("aria-labelledby", heading.id)
    section.appendChild(heading)

    const list = document.createElement("ul")
    list.className = "task-list"
    for (const task of group.active) list.appendChild(buildTaskRow(task, group.name))
    for (const task of group.terminal) list.appendChild(buildTaskRow(task, group.name))
    section.appendChild(list)
    return section
  }

  /**
   * 渲染任务分组；没有变化时保留现有 DOM 与焦点。
   */
  function renderTasks() {
    if (!state.tasksLoaded && !state.tasksError) return
    const groupsRoot = el("taskGroups")
    const empty = el("tasksEmpty")
    const scroll = el("tasksScroll")

    const focusEl = document.activeElement
    const focusTaskId = focusEl && focusEl.dataset ? focusEl.dataset.taskId || "" : ""
    const focusAction = focusEl && focusEl.dataset ? focusEl.dataset.action || "" : ""
    const restore = Boolean(focusTaskId && focusAction && scroll.contains(focusEl))

    if (state.tasksError) {
      groupsRoot.textContent = ""
      empty.hidden = false
      setText(empty, state.tasksError)
      setText(el("taskCount"), "不可用")
      state.taskKey = null
      return
    }

    const key = taskSignature(state.tasks)
    if (key === state.taskKey) return
    state.taskKey = key

    groupsRoot.textContent = ""
    const activeCount = state.tasks.filter((task) => task && TASK_ACTIVE.has(task.state)).length
    setText(el("taskCount"), activeCount > 0 ? activeCount + " 个进行中" : "无进行中")

    if (!state.tasks.length) {
      empty.hidden = false
      setText(empty, "没有任务记录。")
      return
    }

    const groups = groupTasksForPanel(state.tasks, {
      nameOf: (game) => state.taskNames.get(game) || game,
      terminalLimit: TASK_TERMINAL_LIMIT,
    })
    if (!groups.length) {
      empty.hidden = false
      setText(empty, "没有可显示的任务。")
      return
    }
    empty.hidden = true
    groups.forEach((group, index) => {
      groupsRoot.appendChild(buildTaskGroup(group, index))
    })

    if (restore) {
      const buttons = groupsRoot.querySelectorAll("[data-task-id]")
      for (const button of buttons) {
        if (button.dataset.taskId === focusTaskId && button.dataset.action === focusAction) {
          button.focus()
          return
        }
      }
    }
  }

  /**
   * 拉取任务列表。
   */
  async function refreshTasks() {
    const seq = ++state.taskSeq
    try {
      const tasks = await fetchTasks()
      if (seq !== state.taskSeq) return
      state.tasks = tasks
      state.tasksError = ""
      state.tasksLoaded = true
      renderTasks()
    } catch (error) {
      if (seq !== state.taskSeq) return
      state.tasksError = readableError(error, "任务读取失败")
      state.tasksLoaded = true
      renderTasks()
    }
  }

  /**
   * 请求取消一个进行中的任务。
   * @param {object} task - 任务快照。
   * @param {HTMLButtonElement} button - 取消按钮。
   */
  async function cancelPanelTask(task, button) {
    if (!task || typeof task.id !== "string" || !task.id) return
    const gameName = typeof task.game === "string" ? (state.taskNames.get(task.game) || task.game) : ""
    const question = gameName ? "确定取消「" + gameName + "」的任务？" : "确定取消这个任务？"
    if (!window.confirm(question)) return
    button.disabled = true
    button.textContent = "取消中…"
    try {
      const accepted = await cancelTask(task.id)
      toast(accepted ? "已请求取消任务" : "任务已经结束")
      await refreshTasks()
    } catch (error) {
      button.disabled = false
      button.textContent = "取消"
      toast(readableError(error, "取消失败"))
    }
  }

  /**
   * 读取任务时间线并填进展开区。
   * @param {string} taskId - 任务 id。
   * @param {HTMLPreElement} pre - 日志容器。
   */
  async function ensureTaskLog(taskId, pre) {
    try {
      const lines = await fetchTaskLog(taskId)
      state.logCache.set(taskId, lines)
      if (!pre.isConnected) return
      pre.textContent = lines.length ? lines.join("\n") : "这个任务没有日志。"
    } catch (error) {
      if (!pre.isConnected) return
      pre.textContent = readableError(error, "任务日志读取失败")
    }
  }

  /**
   * 展开或收起任务日志。
   * @param {object} task - 任务快照。
   * @param {HTMLButtonElement} button - 日志按钮。
   */
  function toggleTaskLog(task, button) {
    const taskId = task && typeof task.id === "string" ? task.id : ""
    const gameName = task && typeof task.game === "string"
      ? (state.taskNames.get(task.game) || task.game)
      : "任务"
    const pre = taskId ? document.getElementById("task-log-" + taskId) : null
    if (!pre) return
    if (state.openLogs.has(taskId)) {
      state.openLogs.delete(taskId)
      pre.hidden = true
      button.textContent = "日志"
      button.setAttribute("aria-label", "查看" + gameName + "的任务日志")
      button.setAttribute("aria-expanded", "false")
      return
    }
    state.openLogs.add(taskId)
    pre.hidden = false
    button.textContent = "收起"
    button.setAttribute("aria-label", "收起" + gameName + "的任务日志")
    button.setAttribute("aria-expanded", "true")
    const cached = state.logCache.get(taskId)
    if (cached) {
      pre.textContent = cached.length ? cached.join("\n") : "这个任务没有日志。"
      return
    }
    pre.textContent = "正在读取…"
    ensureTaskLog(taskId, pre)
  }

  /* ---------- library ---------- */
  /**
   * 渲染库状态；统计不可用时保留上一份数字并说明错误。
   */
  function renderStats() {
    const summary = state.stats
    if (summary) {
      el("libGames").textContent = String(summary.games)
      el("libEntries").textContent = COUNT_FORMAT.format(summary.entries)
      el("libSize").textContent = formatBytes(summary.bytes)
    } else {
      el("libGames").textContent = "—"
      el("libEntries").textContent = "—"
      el("libSize").textContent = "—"
    }
    setText(el("libraryNote"), state.statsError ||
      (summary ? "统计来自当前索引，下载完成或卸载后会自动刷新。" : "正在读取库统计…"))
  }

  /**
   * 拉取库统计并同步任务里的游戏名。
   */
  async function refreshStats() {
    const seq = ++state.statsSeq
    try {
      const doc = await fetchStats()
      if (seq !== state.statsSeq) return
      state.stats = summarizeLibrary(doc)
      state.statsError = ""
      const names = new Map()
      for (const game of doc.games) {
        if (game && typeof game.id === "string" && typeof game.name === "string" && game.name) {
          names.set(game.id, game.name)
        }
      }
      const namesKey = Array.from(names).map(([id, name]) => id + "=" + name).join("|")
      if (namesKey !== state.namesKey) {
        state.namesKey = namesKey
        state.taskNames = names
        state.taskKey = null
        renderTasks()
      }
      renderStats()
    } catch (error) {
      if (seq !== state.statsSeq) return
      state.statsError = readableError(error, "库统计读取失败")
      renderStats()
    }
  }

  /* ---------- polling ---------- */
  refreshInfo()
  refreshAuth()
  refreshTasks()
  refreshLog()
  refreshStats()

  window.setInterval(() => { if (!document.hidden) refreshInfo() }, INFO_POLL_MS)
  window.setInterval(() => { if (!document.hidden) refreshAuth() }, AUTH_POLL_MS)
  window.setInterval(() => { if (!document.hidden) refreshTasks() }, TASKS_POLL_MS)
  window.setInterval(() => { if (!document.hidden && !state.logPaused) refreshLog() }, LOG_POLL_MS)
  window.setInterval(() => { if (!document.hidden) refreshStats() }, STATS_POLL_MS)
  window.setInterval(renderUptime, 1000)

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return
    refreshInfo()
    refreshAuth()
    refreshTasks()
    if (!state.logPaused) refreshLog()
    refreshStats()
  })
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true })
  } else {
    boot()
  }
}
