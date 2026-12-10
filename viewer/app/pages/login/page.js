/**
 * 登录页：用访问密码或一次性配对码换取会话 cookie。
 *
 * 未认证时服务端只放行 /app/pages/login/style.css 与 /app/pages/login/page.js，因此本模块不 import
 * 其它文件：那些路径会被 401 挡住。纯函数导出给 node:test 直接调用。
 */

const RATE_LIMIT_TEXT = "尝试次数过多，请稍后再试"
const NO_PASSWORD_TEXT = "服务还没有设置访问密码，请先在设置「连接」里设置"
const NETWORK_TEXT = "无法连接服务，请确认服务仍在运行"
const PASSWORD_MIN_LENGTH = 6
const PAIRING_CODE_LENGTH = 8

/**
 * 只接受站内路径作为登录后的跳转目标。
 *
 * 拒绝绝对 URL、协议相对地址（`//host`）、含反斜杠或控制字符的值，
 * 以及登录页自身（避免成功后又回到登录页）。
 * @param {unknown} value - `location.search` 里的 `next`。
 * @returns {string} 安全的站内路径；不合法时返回 `/`。
 */
export function safeNext(value) {
  if (typeof value !== "string") return "/"
  const raw = value.trim()
  if (!raw || raw[0] !== "/") return "/"
  if (raw.startsWith("//")) return "/"
  if (raw.includes("\\")) return "/"
  if (/[\u0000-\u001f\u007f]/u.test(raw)) return "/"
  if (raw === "/login" || raw.startsWith("/login?") || raw === "/login.html") return "/"
  return raw
}

/**
 * 归一化配对码输入：转大写，去掉空白与连字符，只保留前 8 位。
 * @param {unknown} value - 输入框里的文本。
 * @returns {string} 归一化后的码；非字符串返回空串。
 */
export function normalizePairingCode(value) {
  if (typeof value !== "string") return ""
  return value.replace(/[\s-]+/gu, "").toUpperCase().slice(0, PAIRING_CODE_LENGTH)
}

/**
 * 给配对设备起一个能认出来的名字，便于在设置「连接」里撤销。
 * @param {unknown} userAgent - `navigator.userAgent`。
 * @returns {string} 形如 `iPhone Safari`；无法识别时返回 `浏览器`。
 */
export function deviceName(userAgent) {
  const ua = typeof userAgent === "string" ? userAgent : ""
  const platform = /iPhone/u.test(ua)
    ? "iPhone"
    : /iPad/u.test(ua)
      ? "iPad"
      : /Android/u.test(ua)
        ? "Android"
        : /Windows/u.test(ua)
          ? "Windows"
          : /Macintosh|Mac OS X/u.test(ua)
            ? "Mac"
            : "浏览器"
  const browser = /Edg\//u.test(ua)
    ? "Edge"
    : /OPR\//u.test(ua)
      ? "Opera"
      : /Firefox\//u.test(ua)
        ? "Firefox"
        : /Chrome\//u.test(ua)
          ? "Chrome"
          : /Safari\//u.test(ua)
            ? "Safari"
            : ""
  return browser ? platform + " " + browser : platform
}

/**
 * 写入一行状态，并切换色调（成功/失败/中性）。
 * @param {HTMLElement} node - 状态节点。
 * @param {string} message - 文案。
 * @param {"ok"|"error"|""} tone - 色调。
 */
function setStatus(node, message, tone) {
  if (!node) return
  node.textContent = message
  if (tone) node.dataset.tone = tone
  else node.removeAttribute("data-tone")
}

/**
 * 把失败响应翻成一句中文；优先用后端纯文本正文。
 * @param {Response} response - fetch 响应。
 * @param {"password"|"pairing"} kind - 当前登录方式。
 * @returns {Promise<string>} 可展示的文案。
 */
async function failureMessage(response, kind) {
  let detail = ""
  if (typeof response.text === "function") {
    try { detail = await response.text() } catch { detail = "" }
  }
  const message = String(detail).replace(/^\d{3}\s+/u, "").trim()
  if (response.status === 429) return RATE_LIMIT_TEXT
  if (response.status === 409) return NO_PASSWORD_TEXT
  if (response.status === 401) {
    // 两种入口的 401 都只表示凭证不对；补一句下一步，别只报现象。
    return kind === "pairing"
      ? "配对码无效或已过期，请重新生成配对码"
      : "密码不正确，请重试"
  }
  if (message) return message
  return kind === "pairing" ? "配对码无效或已过期，请重新生成配对码" : "登录失败，请重试"
}

/**
 * 提交登录请求；成功时服务端会 Set-Cookie。
 * @param {string} url - 接口地址。
 * @param {object} body - 请求体。
 * @param {"password"|"pairing"} kind - 当前登录方式。
 * @returns {Promise<object>} 响应文档。
 * @throws {Error} 网络失败或 HTTP 非 2xx 时。
 */
async function postJson(url, body, kind) {
  let response
  try {
    response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
    })
  } catch {
    throw new Error(NETWORK_TEXT)
  }
  if (!response || !response.ok) {
    throw new Error(await failureMessage(response || { status: 0 }, kind))
  }
  try {
    return await response.json()
  } catch {
    return {}
  }
}

/**
 * 装配登录页；只在浏览器里调用。
 */
function boot() {
  const passwordForm = document.getElementById("passwordForm")
  const pairingForm = document.getElementById("pairingForm")
  const passwordInput = document.getElementById("passwordInput")
  const pairingInput = document.getElementById("pairingInput")
  const passwordSubmit = document.getElementById("passwordSubmit")
  const pairingSubmit = document.getElementById("pairingSubmit")
  const passwordStatus = document.getElementById("passwordStatus")
  const pairingStatus = document.getElementById("pairingStatus")
  if (!passwordForm || !pairingForm || !passwordInput || !pairingInput) return

  const next = safeNext(new URLSearchParams(window.location.search).get("next"))

  /**
   * 提交期间禁用按钮并显示进度；成功后跳转，失败保留输入。
   * @param {HTMLButtonElement} button - 提交按钮。
   * @param {string} idleText - 空闲文案。
   * @param {string} busyText - 进行中文案。
   * @param {() => Promise<void>} task - 提交动作。
   */
  async function run(button, idleText, busyText, task) {
    button.disabled = true
    button.textContent = busyText
    button.setAttribute("aria-busy", "true")
    try {
      await task()
    } finally {
      button.removeAttribute("aria-busy")
      button.textContent = idleText
      button.disabled = false
    }
  }

  passwordForm.addEventListener("submit", (event) => {
    event.preventDefault()
    const entered = passwordInput.value
    if (entered.length < PASSWORD_MIN_LENGTH) {
      setStatus(passwordStatus, "密码至少 " + PASSWORD_MIN_LENGTH + " 位", "error")
      passwordInput.focus()
      return
    }
    run(passwordSubmit, "用密码登录", "正在验证…", async () => {
      setStatus(passwordStatus, "正在验证…", "")
      try {
        await postJson("/api/auth/login", { password: entered }, "password")
        setStatus(passwordStatus, "登录成功，正在进入…", "ok")
        window.location.assign(next)
      } catch (error) {
        setStatus(passwordStatus, error && error.message ? error.message : "登录失败，请重试", "error")
      }
    })
  })

  pairingForm.addEventListener("submit", (event) => {
    event.preventDefault()
    const code = normalizePairingCode(pairingInput.value)
    if (code.length !== PAIRING_CODE_LENGTH) {
      setStatus(pairingStatus, "配对码是 8 位，形如 ABCD-EFGH", "error")
      pairingInput.focus()
      return
    }
    run(pairingSubmit, "用配对码登录", "正在兑换…", async () => {
      setStatus(pairingStatus, "正在兑换…", "")
      try {
        await postJson(
          "/api/auth/pairing/redeem",
          { code, name: deviceName(navigator.userAgent) },
          "pairing",
        )
        setStatus(pairingStatus, "登录成功，正在进入…", "ok")
        window.location.assign(next)
      } catch (error) {
        setStatus(pairingStatus, error && error.message ? error.message : "登录失败，请重试", "error")
      }
    })
  })
}

if (typeof document !== "undefined" && typeof window !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true })
  } else {
    boot()
  }
}
