import {
  allowFirewallPort, createPairing, fetchAuthStatus, fetchDevices, fetchFirewallStatus,
  fetchPairing, fetchPanelInfo, fetchSettings, logoutSession, MIN_PASSWORD_LENGTH,
  revokeDevice, saveLanEnabled, saveProxySettings, setAccessPassword,
} from "./core/panel.js"

const TIME_FORMAT = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit" })
const STAMP_FORMAT = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
})

/**
 * 取元素；缺元素时返回 null。
 * @param {string} id - 元素 id。
 * @returns {HTMLElement|null} 元素。
 */
function byId(id) {
  return document.getElementById(id)
}

/**
 * 写文本；元素不存在时跳过。
 * @param {HTMLElement|null} node - 目标节点。
 * @param {string} value - 文本。
 * @returns {void}
 */
function setText(node, value) {
  if (node) node.textContent = value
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
 * 写入状态文案并切换色调。
 * @param {HTMLElement|null} node - 状态节点。
 * @param {string} message - 文案。
 * @param {"ok"|"error"|""} [tone] - 色调。
 * @returns {void}
 */
function setNote(node, message, tone) {
  if (!node) return
  node.textContent = message
  node.classList.toggle("is-error", tone === "error")
  node.classList.toggle("is-ok", tone === "ok")
}

/**
 * 把 ISO 时间格式成月日与时分；无法解析时返回空串。
 * @param {unknown} value - ISO 时间。
 * @returns {string} 如 `11/11 14:02`。
 */
function formatStamp(value) {
  if (typeof value !== "string" || !value) return ""
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? "" : STAMP_FORMAT.format(date)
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
 * 复制文本；剪贴板不可用时退回临时输入框。
 * @param {string} value - 要复制的文本。
 * @returns {Promise<boolean>} 是否复制成功。
 */
async function copyText(value) {
  if (!value) return false
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(value)
      return true
    }
  } catch (_error) {
    // 权限被拒时继续走兜底方案。
  }
  try {
    const input = document.createElement("textarea")
    input.value = value
    input.setAttribute("readonly", "")
    input.style.position = "fixed"
    input.style.opacity = "0"
    document.body.appendChild(input)
    input.select()
    const ok = document.execCommand("copy")
    document.body.removeChild(input)
    return ok
  } catch (_error) {
    return false
  }
}

/**
 * 设置弹窗里的「连接」页：局域网开关、访问地址、密码、配对码、设备与会话。
 *
 * 独立控制面板的连接部分已并入这里；`/panel` 只留日志与诊断，不再从主页
 * 提供入口。所有请求复用 `core/panel.js` 里的接口封装，失败时保留上一次
 * 成功的数据。
 * @param {{toast?: (message: string) => void}} [options] - 依赖注入。
 * @returns {{refresh: () => Promise<void>}} 控制器。
 */
export function createConnectionSettings(options = {}) {
  const toast = typeof options.toast === "function" ? options.toast : () => {}

  const el = {
    lanSwitch: byId("settingsLanSwitch"),
    lanStatus: byId("settingsLanStatus"),
    firewallStatus: byId("settingsFirewallStatus"),
    firewallFix: byId("settingsFirewallFix"),
    port: byId("settingsPort"),
    bind: byId("settingsBind"),
    address: byId("settingsAddress"),
    copyAddress: byId("settingsCopyAddress"),
    lanNote: byId("settingsLanNote"),
    lanUrls: byId("settingsLanUrls"),
    qr: byId("settingsQr"),
    qrNote: byId("settingsQrNote"),
    authSummary: byId("settingsAuthSummary"),
    passwordState: byId("settingsPasswordState"),
    passwordForm: byId("settingsPasswordForm"),
    passwordNew: byId("settingsPasswordNew"),
    passwordConfirm: byId("settingsPasswordConfirm"),
    passwordSave: byId("settingsPasswordSave"),
    passwordStatus: byId("settingsPasswordStatus"),
    pairingCreate: byId("settingsPairingCreate"),
    pairingBox: byId("settingsPairingBox"),
    pairingCode: byId("settingsPairingCode"),
    pairingExpiry: byId("settingsPairingExpiry"),
    pairingCopy: byId("settingsPairingCopy"),
    pairingHint: byId("settingsPairingHint"),
    pairingStatus: byId("settingsPairingStatus"),
    deviceList: byId("settingsDeviceList"),
    deviceEmpty: byId("settingsDeviceEmpty"),
    sessionHint: byId("settingsSessionHint"),
    logoutBtn: byId("settingsLogoutBtn"),
    logoutStatus: byId("settingsLogoutStatus"),
    proxyMode: byId("settingsProxyMode"),
    proxyUrl: byId("settingsProxyUrl"),
    proxySave: byId("settingsProxySave"),
    proxyStatus: byId("settingsProxyStatus"),
  }

  if (!el.lanSwitch || !el.passwordForm) return { refresh: async () => {} }

  let info = null
  let auth = null
  let devices = []
  let pairingDeadline = 0
  let pairingCode = ""
  let pairingTimer = 0
  let qrTarget = ""
  let infoSeq = 0
  let authSeq = 0
  let deviceSeq = 0
  let authError = ""
  let savedProxyUrl = ""
  const busy = {
    lan: false, password: false, pairing: false, devices: false, logout: false, proxy: false,
    firewall: false,
  }
  let firewallState = null

  /**
   * 配对提示：优先给出手机能直接打开的 /login 地址。
   * @returns {string} 提示文案。
   */
  function pairingHintText() {
    const base = info && info.urls.length ? info.urls[0].replace(/\/+$/u, "") : ""
    return base
      ? "在手机浏览器打开 " + base + "/login，输入这串配对码。"
      : "在手机浏览器打开局域网地址，进入 /login 输入这串配对码。"
  }

  /**
   * 停掉配对码倒计时。
   * @returns {void}
   */
  function stopPairingTimer() {
    if (pairingTimer === 0) return
    window.clearInterval(pairingTimer)
    pairingTimer = 0
  }

  /**
   * 收起配对码。
   * @returns {void}
   */
  function hidePairing() {
    stopPairingTimer()
    pairingCode = ""
    pairingDeadline = 0
    if (el.pairingBox) el.pairingBox.hidden = true
    setText(el.pairingCode, "—")
    setText(el.pairingExpiry, "—")
  }

  /**
   * 刷新配对码倒计时；过期后自动收起。
   * @returns {void}
   */
  function tickPairing() {
    if (!pairingDeadline) return
    if (Date.now() >= pairingDeadline) {
      hidePairing()
      setNote(el.pairingStatus, "配对码已过期，请重新生成。", "error")
      updatePairingButton()
      return
    }
    setText(el.pairingExpiry,
      "有效期至 " + TIME_FORMAT.format(new Date(pairingDeadline)) +
      "，剩余 " + pairingLeft(pairingDeadline))
  }

  /**
   * 按钮文案跟着是否已有配对码走。
   * @returns {void}
   */
  function updatePairingButton() {
    if (!el.pairingCreate) return
    el.pairingCreate.textContent = pairingCode ? "重新生成配对码" : "生成配对码"
    el.pairingCreate.disabled = busy.pairing || !(auth && auth.authenticated)
  }

  /**
   * 渲染一条待用配对码。
   * @param {{code: string, expiresAt: string}|null} pairing - 配对码。
   * @returns {void}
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
    pairingCode = pairing.code
    pairingDeadline = deadline
    setText(el.pairingCode, pairing.code)
    if (el.pairingBox) el.pairingBox.hidden = false
    setText(el.pairingHint, pairingHintText())
    stopPairingTimer()
    tickPairing()
    pairingTimer = window.setInterval(tickPairing, 1000)
    updatePairingButton()
  }

  /**
   * 渲染访问地址、二维码与额外局域网地址。
   * @returns {void}
   */
  function renderInfo() {
    const primary = info && info.urls.length ? info.urls[0] : ""
    setText(el.address, primary || "地址未知")
    if (el.copyAddress) el.copyAddress.disabled = !primary
    if (el.lanSwitch) {
      el.lanSwitch.disabled = !info || busy.lan
      el.lanSwitch.setAttribute("aria-checked", info && info.lanEnabled ? "true" : "false")
    }
    setText(el.port, info ? String(info.port) : "—")
    setText(el.bind, info ? info.lanAddress : "—")

    if (info) {
      setNote(el.lanStatus, info.lanEnabled
        ? "局域网访问已开启，已连接 " + info.lanClients + " 台设备"
        : "仅本机可访问", info.lanEnabled ? "ok" : "")
    } else {
      setNote(el.lanStatus, "正在读取服务信息…", "")
    }

    const extra = info && info.lanEnabled ? info.urls.slice(1) : []
    if (el.lanUrls) {
      el.lanUrls.textContent = ""
      el.lanUrls.hidden = extra.length === 0
      for (const url of extra) {
        const row = document.createElement("li")
        const link = document.createElement("a")
        link.href = url
        link.textContent = url
        link.target = "_blank"
        link.rel = "noopener"
        link.addEventListener("click", (event) => {
          event.preventDefault()
          copyText(url).then((ok) => {
            toast(ok ? "局域网地址已复制" : "复制失败，请手动选择地址")
          })
        })
        row.appendChild(link)
        el.lanUrls.appendChild(row)
      }
    }
    if (el.lanNote) el.lanNote.hidden = extra.length === 0

    renderQr(primary)
    if (pairingCode) setText(el.pairingHint, pairingHintText())
    renderAuth()
  }

  /**
   * 加载二维码；失败时退回文字说明，不抛异常。
   * @param {string} primary - 二维码目标地址。
   * @returns {void}
   */
  function renderQr(primary) {
    if (!el.qr) return
    if (!primary) {
      qrTarget = ""
      el.qr.hidden = true
      el.qr.removeAttribute("src")
      setText(el.qrNote, "地址未知，无法生成二维码。")
      return
    }
    if (qrTarget === primary) return
    qrTarget = primary
    el.qr.hidden = true
    setText(el.qrNote, "二维码生成中…")
    el.qr.onload = () => {
      el.qr.hidden = false
      setText(el.qrNote, "扫码在手机上打开片库。")
    }
    el.qr.onerror = () => {
      el.qr.hidden = true
      setText(el.qrNote, "二维码不可用，可复制上方地址。")
    }
    el.qr.src = "/api/panel/qr.svg?target=" + encodeURIComponent(primary)
  }

  /**
   * 渲染身份摘要与密码表单的可用状态。
   * @returns {void}
   */
  function renderAuth() {
    const canManage = Boolean(auth && auth.authenticated)
    if (el.authSummary) {
      el.authSummary.classList.remove("is-error")
      if (authError) {
        el.authSummary.classList.add("is-error")
        setText(el.authSummary, authError)
      } else {
        setText(el.authSummary, auth
          ? (auth.local ? "本机访问" : "已认证浏览") + "，已配对 " + auth.deviceCount + " 台设备"
          : "正在读取…")
      }
    }
    setText(el.passwordState, !auth
      ? "正在读取…"
      : auth.passwordSet
        ? "已设置。局域网设备可以用访问密码登录。"
        : "未设置。局域网设备只能先用配对码登录。")

    if (el.passwordNew) el.passwordNew.disabled = !canManage
    if (el.passwordConfirm) el.passwordConfirm.disabled = !canManage
    if (el.passwordSave && !busy.password) {
      el.passwordSave.disabled = !canManage
      el.passwordSave.textContent = auth && auth.passwordSet ? "修改密码" : "设置密码"
    }
    if (el.logoutBtn && !busy.logout) {
      el.logoutBtn.disabled = !canManage
      el.logoutBtn.textContent = "退出登录"
    }
    setText(el.sessionHint, auth
      ? (auth.local
        ? "本机回环始终直接放行，退出不会影响本机继续使用。"
        : "局域网设备退出后需要重新登录。")
      : "正在读取会话…")
    updatePairingButton()

    if (!canManage) {
      devices = []
      renderDevices()
    }
  }

  /**
   * 渲染已配对设备；撤销按钮逐个绑定。
   * @returns {void}
   */
  function renderDevices() {
    if (!el.deviceList) return
    el.deviceList.textContent = ""
    if (!el.deviceEmpty) return
    if (!auth || !auth.authenticated) {
      el.deviceEmpty.hidden = false
      setText(el.deviceEmpty, "需要登录后才能查看设备")
      return
    }
    if (!devices.length) {
      el.deviceEmpty.hidden = false
      setText(el.deviceEmpty, "还没有已配对的设备")
      return
    }
    el.deviceEmpty.hidden = true
    const fragment = document.createDocumentFragment()
    for (const device of devices) {
      const row = document.createElement("li")
      row.className = "conn-device"

      const text = document.createElement("div")
      text.className = "conn-device-text"
      const name = document.createElement("span")
      name.className = "conn-device-name"
      name.textContent = device.name
      const meta = document.createElement("span")
      meta.className = "conn-device-meta"
      const lastUsed = formatStamp(device.lastUsedAt)
      meta.textContent = lastUsed ? "最近使用 " + lastUsed : "尚未使用"
      text.append(name, meta)

      const revoke = document.createElement("button")
      revoke.type = "button"
      revoke.className = "btn btn-quiet"
      revoke.textContent = "撤销"
      revoke.setAttribute("aria-label", "撤销 " + device.name + " 的访问权限")
      revoke.addEventListener("click", () => { revokeAccess(device, revoke) })

      row.append(text, revoke)
      fragment.appendChild(row)
    }
    el.deviceList.appendChild(fragment)
  }

  /**
   * 渲染防火墙状态与放行按钮。
   * @returns {void}
   */
  function renderFirewall() {
    const state = firewallState
    if (!state) {
      setNote(el.firewallStatus, "正在检查防火墙…", "")
      if (el.firewallFix) el.firewallFix.disabled = true
      return
    }
    if (!state.supported) {
      setNote(el.firewallStatus, "非 Windows 系统，不需要放行防火墙。", "")
      if (el.firewallFix) el.firewallFix.disabled = true
      return
    }
    if (state.ruleExists) {
      setNote(el.firewallStatus, "已放行端口 " + state.port + "。", "ok")
      if (el.firewallFix) el.firewallFix.disabled = true
      return
    }
    setNote(
      el.firewallStatus,
      "端口 " + state.port + " 未放行，手机可能连不上。放行需要一次管理员授权。",
      "error",
    )
    if (el.firewallFix) el.firewallFix.disabled = false
  }

  /**
   * 读取防火墙状态；失败只写状态，不影响连接面板其它内容。
   * @returns {Promise<void>} 完成后重画。
   */
  async function loadFirewall() {
    try {
      firewallState = await fetchFirewallStatus()
    } catch (error) {
      firewallState = null
      setNote(el.firewallStatus, readableError(error, "防火墙状态读取失败"), "error")
      if (el.firewallFix) el.firewallFix.disabled = true
      return
    }
    renderFirewall()
  }

  if (el.firewallFix) {
    el.firewallFix.addEventListener("click", async () => {
      if (busy.firewall) return
      busy.firewall = true
      el.firewallFix.disabled = true
      const label = el.firewallFix.textContent
      el.firewallFix.textContent = "等待授权…"
      setNote(el.firewallStatus, "如弹出管理员授权，请点「是」。", "")
      try {
        const result = await allowFirewallPort()
        firewallState = result
        toast(result.ok ? "防火墙已放行" : (result.message || "放行未生效"))
      } catch (error) {
        setNote(el.firewallStatus, readableError(error, "防火墙放行失败"), "error")
      } finally {
        busy.firewall = false
        el.firewallFix.textContent = label
        if (firewallState) renderFirewall()
      }
    })
  }

  /**
   * 读取服务信息。
   * @returns {Promise<void>} 完成后重画。
   */
  async function loadInfo() {
    const seq = ++infoSeq
    try {
      const next = await fetchPanelInfo()
      if (seq !== infoSeq) return
      info = next
      renderInfo()
    } catch (error) {
      if (seq !== infoSeq) return
      setNote(el.lanStatus, readableError(error, "服务信息读取失败"), "error")
      if (el.lanSwitch) el.lanSwitch.disabled = true
      setText(el.address, "地址读取失败")
      if (el.copyAddress) el.copyAddress.disabled = true
    }
  }

  /**
   * 读取身份状态；已认证时继续读设备与配对码。
   * @returns {Promise<void>} 完成后重画。
   */
  async function loadAuth() {
    const seq = ++authSeq
    try {
      const next = await fetchAuthStatus()
      if (seq !== authSeq) return
      auth = next
      authError = ""
      renderAuth()
      if (!auth.authenticated) {
        hidePairing()
        renderDevices()
        updatePairingButton()
        return
      }
      await Promise.all([loadDevices(), loadPairing()])
    } catch (error) {
      if (seq !== authSeq) return
      authError = readableError(error, "身份状态读取失败")
      renderAuth()
    }
  }

  /**
   * 读取已配对设备。
   * @returns {Promise<void>} 完成后重画。
   */
  async function loadDevices() {
    if (!auth || !auth.authenticated) {
      devices = []
      renderDevices()
      return
    }
    const seq = ++deviceSeq
    try {
      const next = await fetchDevices()
      if (seq !== deviceSeq) return
      devices = next
      renderDevices()
    } catch (error) {
      if (seq !== deviceSeq) return
      devices = []
      renderDevices()
      if (el.deviceEmpty) {
        el.deviceEmpty.hidden = false
        setText(el.deviceEmpty, readableError(error, "设备列表读取失败"))
      }
    }
  }

  /**
   * 读取待用配对码；没有时静默收起。
   * @returns {Promise<void>} 完成后重画。
   */
  async function loadPairing() {
    if (!auth || !auth.authenticated) {
      hidePairing()
      updatePairingButton()
      return
    }
    try {
      renderPairing(await fetchPairing())
    } catch (error) {
      hidePairing()
      setNote(el.pairingStatus, readableError(error, "配对码读取失败"), "error")
      updatePairingButton()
    }
  }

  /**
   * 撤销一台设备。
   * @param {object} device - 设备记录。
   * @param {HTMLButtonElement} button - 撤销按钮。
   * @returns {Promise<void>} 完成后刷新。
   */
  async function revokeAccess(device, button) {
    if (!window.confirm("确定撤销「" + device.name + "」？这台设备需要重新登录。")) return
    if (busy.devices) return
    busy.devices = true
    button.disabled = true
    button.textContent = "撤销中…"
    try {
      await revokeDevice(device.id)
      toast("已撤销「" + device.name + "」")
      await Promise.all([loadDevices(), loadAuth()])
    } catch (error) {
      button.disabled = false
      button.textContent = "撤销"
      toast(readableError(error, "撤销失败"))
    } finally {
      busy.devices = false
    }
  }

  el.lanSwitch.addEventListener("click", async () => {
    if (!info || busy.lan) return
    const next = !info.lanEnabled
    if (next && auth && !auth.passwordSet && auth.deviceCount === 0) {
      setNote(el.lanStatus, "请先设置访问密码或生成配对码，再开启局域网访问。", "error")
      return
    }
    busy.lan = true
    el.lanSwitch.disabled = true
    el.lanSwitch.setAttribute("aria-checked", next ? "true" : "false")
    setNote(el.lanStatus, next ? "正在开启局域网访问…" : "正在关闭局域网访问…", "")
    try {
      const doc = await saveLanEnabled(next)
      const applied = typeof doc.lanEnabled === "boolean" ? doc.lanEnabled : next
      info = Object.assign({}, info, { lanEnabled: applied })
      toast(applied ? "局域网访问已开启" : "局域网访问已关闭")
      await loadInfo()
    } catch (error) {
      setNote(el.lanStatus, readableError(error, "设置保存失败"), "error")
      renderInfo()
    } finally {
      busy.lan = false
      if (el.lanSwitch) el.lanSwitch.disabled = !info
    }
  })

  if (el.copyAddress) {
    el.copyAddress.addEventListener("click", () => {
      const primary = info && info.urls.length ? info.urls[0] : ""
      copyText(primary).then((ok) => {
        toast(ok ? "访问地址已复制" : "复制失败，请手动选择地址")
      })
    })
  }

  el.passwordForm.addEventListener("submit", async (event) => {
    event.preventDefault()
    if (busy.password) return
    const candidate = el.passwordNew ? el.passwordNew.value : ""
    if (candidate.length < MIN_PASSWORD_LENGTH) {
      setNote(el.passwordStatus, "密码至少 " + MIN_PASSWORD_LENGTH + " 位", "error")
      if (el.passwordNew) el.passwordNew.focus()
      return
    }
    if (candidate !== (el.passwordConfirm ? el.passwordConfirm.value : "")) {
      setNote(el.passwordStatus, "两次输入的密码不一致", "error")
      if (el.passwordConfirm) el.passwordConfirm.focus()
      return
    }
    busy.password = true
    if (el.passwordSave) {
      el.passwordSave.disabled = true
      el.passwordSave.textContent = "正在保存…"
    }
    setNote(el.passwordStatus, "正在保存…", "")
    try {
      const hadPassword = Boolean(auth && auth.passwordSet)
      await setAccessPassword(candidate)
      if (el.passwordNew) el.passwordNew.value = ""
      if (el.passwordConfirm) el.passwordConfirm.value = ""
      setNote(el.passwordStatus, hadPassword
        ? "访问密码已更新"
        : "访问密码已设置，局域网设备可以用它登录。", "ok")
      await loadAuth()
    } catch (error) {
      setNote(el.passwordStatus, readableError(error, "密码保存失败"), "error")
    } finally {
      busy.password = false
      if (el.passwordSave) {
        el.passwordSave.disabled = !(auth && auth.authenticated)
        el.passwordSave.textContent = auth && auth.passwordSet ? "修改密码" : "设置密码"
      }
    }
  })

  if (el.pairingCreate) {
    el.pairingCreate.addEventListener("click", async () => {
      if (busy.pairing) return
      busy.pairing = true
      updatePairingButton()
      setNote(el.pairingStatus, "", "")
      try {
        const pairing = await createPairing({ label: "设置" })
        renderPairing(pairing)
        setNote(el.pairingStatus, "配对码已生成，10 分钟内有效。", "ok")
      } catch (error) {
        setNote(el.pairingStatus, readableError(error, "配对码生成失败"), "error")
      } finally {
        busy.pairing = false
        updatePairingButton()
      }
    })
  }

  if (el.pairingCopy) {
    el.pairingCopy.addEventListener("click", () => {
      if (!pairingCode) return
      copyText(pairingCode).then((ok) => {
        toast(ok ? "配对码已复制" : "复制失败，请手动输入配对码")
      })
    })
  }

  if (el.logoutBtn) {
    el.logoutBtn.addEventListener("click", async () => {
      if (busy.logout || !auth) return
      busy.logout = true
      el.logoutBtn.disabled = true
      el.logoutBtn.textContent = "正在退出…"
      try {
        await logoutSession()
        if (!auth.local) {
          window.location.assign("/login")
          return
        }
        setNote(el.logoutStatus, "已退出登录", "ok")
        await loadAuth()
      } catch (error) {
        setNote(el.logoutStatus, readableError(error, "退出失败"), "error")
      } finally {
        busy.logout = false
        if (el.logoutBtn) {
          el.logoutBtn.disabled = false
          el.logoutBtn.textContent = "退出登录"
        }
      }
    })
  }

  /**
   * 按代理模式启用或禁用地址输入框。
   * @returns {void}
   */
  function syncProxyControls() {
    if (!el.proxyMode || !el.proxyUrl) return
    const manual = el.proxyMode.value === "manual"
    el.proxyUrl.disabled = !manual
  }

  /**
   * 渲染代理设置；字段缺失或类型不对时保持原样。
   * @param {object} doc - `/api/settings` 返回的设置文档。
   * @returns {void}
   */
  function renderProxy(doc) {
    if (doc && typeof doc.proxyUrl === "string") savedProxyUrl = doc.proxyUrl
    if (el.proxyMode && doc && ["auto", "manual", "off"].includes(doc.proxyMode)) {
      el.proxyMode.value = doc.proxyMode
    }
    if (el.proxyUrl && doc && typeof doc.proxyUrl === "string") {
      el.proxyUrl.value = doc.proxyUrl
    }
    syncProxyControls()
  }

  /**
   * 读取代理设置；失败只写状态，不影响连接面板其它内容。
   * @returns {Promise<void>} 完成后重画。
   */
  async function loadProxy() {
    if (!el.proxyMode || !el.proxySave) return
    try {
      renderProxy(await fetchSettings())
    } catch (error) {
      setNote(el.proxyStatus, readableError(error, "代理设置读取失败"), "error")
    }
  }

  if (el.proxyMode) {
    el.proxyMode.addEventListener("change", () => {
      syncProxyControls()
      if (el.proxyMode.value === "manual" && el.proxyUrl) el.proxyUrl.focus()
    })
  }

  if (el.proxySave) {
    el.proxySave.addEventListener("click", async () => {
      if (busy.proxy || !el.proxyMode) return
      const mode = el.proxyMode.value
      // 非手动模式沿用上次保存的地址，避免把输入框里没保存的草稿写进去。
      const url = mode === "manual"
        ? (el.proxyUrl ? el.proxyUrl.value.trim() : "")
        : savedProxyUrl
      if (mode === "manual" && !url) {
        setNote(el.proxyStatus, "手动代理需要填写地址，例如 127.0.0.1:7890", "error")
        if (el.proxyUrl) el.proxyUrl.focus()
        return
      }
      busy.proxy = true
      el.proxySave.disabled = true
      setNote(el.proxyStatus, "正在保存…", "")
      try {
        renderProxy(await saveProxySettings(mode, url))
        setNote(el.proxyStatus, mode === "off"
          ? "已保存：更新、插件下载与汉化词表不使用代理。"
          : "已保存：更新、插件下载与汉化词表立即使用新的代理设置。", "ok")
      } catch (error) {
        setNote(el.proxyStatus, readableError(error, "代理设置保存失败"), "error")
      } finally {
        busy.proxy = false
        el.proxySave.disabled = false
      }
    })
  }

  // 读取失败时也按当前模式决定地址框是否可用。
  syncProxyControls()

  /**
   * 打开设置或切到「连接」时刷新一次；失败时保留旧数据。
   * @returns {Promise<void>} 三块读取都结束后完成。
   */
  async function refresh() {
    await Promise.all([loadInfo(), loadAuth(), loadProxy(), loadFirewall()])
  }

  return { refresh }
}
