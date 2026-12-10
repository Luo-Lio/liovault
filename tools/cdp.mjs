/**
 * 极简 CDP 驱动:通过 Chrome 的 --remote-debugging-port 控制真实浏览器,支持跨域 iframe。
 *
 * 为什么自己写而不是装 Playwright/agent-browser:本项目只要"导航 + 取资源清单 + 执行 JS +
 * 截图",Node 22 自带 WebSocket 即可零依赖完成;agent-browser 还要额外拉 500MB Chromium,
 * 且那套浏览器里没有用户手工会话的登录态。
 *
 * 为什么要附加到子目标:DMM 把游戏放在 #game_frame 这个**跨域** iframe 里,主文档的
 * Runtime.evaluate 进不去,必须用扁平化会话(Target.attachToTarget + sessionId)附加。
 *
 * 用法:
 *   node tools/cdp.mjs targets                # 列出全部目标(page / iframe / worker)
 *   node tools/cdp.mjs url                    # 顶层页面地址
 *   node tools/cdp.mjs goto <url>             # 顶层导航
 *   node tools/cdp.mjs res                    # 已加载资源清单(可配合 --target)
 *   node tools/cdp.mjs eval "<js>"            # 求值(可配合 --target)
 *   node tools/cdp.mjs eval --file probe.js   # 从文件读表达式,适合多行脚本
 *   node tools/cdp.mjs shot <path>            # 截图(仅顶层目标)
 *   node tools/cdp.mjs cast <path>            # 抓一帧页面合成画面,不受窗口遮挡影响
 *   node tools/cdp.mjs shotwin <path>         # 退路:用 PowerShell 抓窗口画面
 *
 * 全局参数:--target <targetId> 指定目标;缺省取第一个顶层页面。
 * 端口默认 9222,可用环境变量 DSV_CDP_PORT 覆盖。
 */

import { writeFileSync } from 'node:fs'

const PORT = process.env.DSV_CDP_PORT ?? '9222'
const BASE = `http://127.0.0.1:${PORT}`

/**
 * 读取浏览器的 WebSocket 调试地址。
 * @returns {Promise<string>} 浏览器级 ws 地址。
 */
async function browserSocket() {
  const response = await fetch(`${BASE}/json/version`)
  if (!response.ok) throw new Error(`读不到 /json/version: HTTP ${response.status}`)
  return (await response.json()).webSocketDebuggerUrl
}

/**
 * 建立一个带 RPC 的 WebSocket 会话。
 * @param {string} url - ws 地址。
 * @returns {Promise<{send: Function, close: Function, on: Function}>} 发送器、关闭函数与事件订阅。
 */
async function openSocket(url) {
  const socket = new WebSocket(url)
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true })
    socket.addEventListener('error', () => reject(new Error('CDP WebSocket 连接失败')), { once: true })
  })
  let nextId = 0
  const pending = new Map()
  const listeners = new Set()
  socket.addEventListener('message', (event) => {
    const message = JSON.parse(event.data)
    if (message.id && pending.has(message.id)) {
      const slot = pending.get(message.id)
      pending.delete(message.id)
      if (message.error) slot.reject(new Error(`${message.error.message}(${message.error.code})`))
      else slot.resolve(message.result)
      return
    }
    for (const listener of listeners) listener(message)
  })
  /**
   * 发一条命令。
   * @param {string} method - CDP 方法名。@param {object} [params] - 参数。@param {string} [sessionId] - 扁平会话 id。
   * @returns {Promise<any>} 结果。
   */
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++nextId
    pending.set(id, { resolve, reject })
    const payload = { id, method, params }
    if (sessionId) payload.sessionId = sessionId
    socket.send(JSON.stringify(payload))
  })
  /** @param {Function} listener - 收到非应答消息时的回调。@returns {Function} 取消订阅函数。 */
  const on = (listener) => {
    listeners.add(listener)
    return () => listeners.delete(listener)
  }
  return { send, close: () => socket.close(), on, socket }
}

/**
 * 列出浏览器下所有可附加目标。
 * @returns {Promise<object[]>} 目标数组,含 targetId/type/title/url。
 */
async function listTargets() {
  const browser = await openSocket(await browserSocket())
  try {
    const { targetInfos } = await browser.send('Target.getTargets')
    return targetInfos.filter((item) => ['page', 'iframe', 'webview'].includes(item.type))
  } finally {
    browser.close()
  }
}

/**
 * 附加到一个目标并返回可在其上下文里执行命令的会话。
 * @param {string} targetId - 目标 id。
 * @returns {Promise<{send: Function, close: Function, on: Function}>} 会话发送器、关闭函数与事件订阅。
 */
async function attach(targetId) {
  const browser = await openSocket(await browserSocket())
  const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true })
  return {
    send: (method, params) => browser.send(method, params, sessionId),
    close: () => browser.close(),
    on: (listener) => browser.on((message) => {
      if (message.sessionId !== sessionId) return
      listener(message)
    }),
  }
}

/**
 * 解析命令行里的全局参数。
 * @param {string[]} argv - 参数数组。
 * @returns {{rest: string[], target?: string, file?: string}} 去掉全局参数后的剩余参数、目标 id 与脚本文件。
 */
function parseArgs(argv) {
  const rest = []
  let target
  let file
  for (let index = 0; index < argv.length; index += 1) {
    if (argv[index] === '--target') {
      target = argv[index + 1]
      index += 1
    } else if (argv[index] === '--file') {
      file = argv[index + 1]
      index += 1
    } else rest.push(argv[index])
  }
  return { rest, target, file }
}

/**
 * 在目标上下文求值一个表达式。
 * @param {{send: Function}} session - 已附加会话。@param {string} expression - 单表达式。
 * @returns {Promise<any>} 表达式结果的 JSON 值。
 */
async function evaluate(session, expression) {
  const outcome = await session.send('Runtime.evaluate', {
    expression,
    returnByValue: true,
    awaitPromise: true,
  })
  if (outcome.exceptionDetails) throw new Error(outcome.exceptionDetails.text ?? '页面求值异常')
  return outcome.result.value
}

/**
 * 入口。
 * @returns {Promise<void>}
 */
async function main() {
  const { rest, target, file } = parseArgs(process.argv.slice(2))
  const [command, ...args] = rest
  if (!command) throw new Error('缺少子命令: targets | url | goto | res | eval | shot | shotwin')

  if (command === 'targets') {
    for (const item of await listTargets()) console.log(`${item.targetId}\t${item.type}\t${item.title}\t${item.url.slice(0, 120)}`)
    return
  }
  if (command === 'raise') {
    const browser = await openSocket(await browserSocket())
    try {
      const chosenTarget = target ?? (await listTargets()).find((item) => item.type === 'page')?.targetId
      const { windowId, bounds } = await browser.send('Browser.getWindowForTarget', { targetId: chosenTarget })
      await browser.send('Browser.setWindowBounds', { windowId, bounds: { windowState: 'normal' } })
      await browser.send('Browser.setWindowBounds', { windowId, bounds: { windowState: 'maximized' } })
      console.log(`已提升 window=${windowId} 原位置=${JSON.stringify(bounds)}`)
    } finally {
      browser.close()
    }
    return
  }
  if (command === 'shotwin') {
    const { execFileSync } = await import('node:child_process')
    const path = args[0] ?? 'data/refs/window.png'
    execFileSync('powershell', ['-NoProfile', '-Command', `
      Add-Type -AssemblyName System.Windows.Forms,System.Drawing
      $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
      $bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
      $g = [System.Drawing.Graphics]::FromImage($bmp)
      $g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
      $bmp.Save('${path.replace(/\\/g, '\\\\')}', [System.Drawing.Imaging.ImageFormat]::Png)
    `], { stdio: 'inherit' })
    console.log(`已写入 ${path}`)
    return
  }

  const chosen = target ?? (await listTargets()).find((item) => item.type === 'page')?.targetId
  if (!chosen) throw new Error('没有可附加目标')
  const session = await attach(chosen)
  try {
    if (command === 'url') console.log(await evaluate(session, 'location.href'))
    else if (command === 'front') {
      await session.send('Page.bringToFront')
      console.log('已置前')
    } else if (command === 'goto') {
      const url = args[0]
      if (!url) throw new Error('goto 需要 URL')
      await session.send('Page.navigate', { url })
      console.log(url)
    } else if (command === 'res') {
      const raw = await evaluate(session, `JSON.stringify(performance.getEntriesByType('resource').map(r => [r.name, Math.round(r.transferSize || 0), r.initiatorType]))`)
      for (const [name, size, kind] of JSON.parse(raw)) console.log(`${String(size).padStart(9)}  ${kind.padEnd(10)}  ${name}`)
    } else if (command === 'eval') {
      const expression = file ? (await import('node:fs')).readFileSync(file, 'utf8') : args.join(' ')
      console.log(JSON.stringify(await evaluate(session, expression), null, 2))
    } else if (command === 'record') {
      const dir = args[0] ?? '.workbuddy/tmp/record'
      const maxFrames = Number(args[1] ?? 400)
      const maxSeconds = Number(args[2] ?? 120)
      const fps = Number(args[3] ?? 15)
      const maxWidth = Number(args[4] ?? 720)
      const quality = Number(args[5] ?? 55)
      const { mkdirSync, writeFileSync: write } = await import('node:fs')
      mkdirSync(dir, { recursive: true })
      const index = []
      const started = Date.now()
      const interval = 1000 / fps
      let nextDue = 0
      await session.send('Page.enable')
      let resolveOnce = () => {}
      const done = new Promise((resolve) => { resolveOnce = resolve })
      const timer = setTimeout(() => resolveOnce('超时'), maxSeconds * 1000)
      // 靠延迟 ack 限流:一次只有一帧在途,ack 推迟到下一帧的应到时刻
      session.on((message) => {
        if (message.method !== 'Page.screencastFrame') return
        const { data, sessionId: frameId, metadata } = message.params
        const now = Date.now()
        if (index.length < maxFrames && now >= nextDue) {
          const name = `f${String(index.length).padStart(4, '0')}.jpg`
          write(`${dir}/${name}`, Buffer.from(data, 'base64'))
          index.push({ name, at: metadata.timestamp, ms: now - started })
          nextDue = now + interval
        }
        const wait = Math.max(0, nextDue - Date.now())
        setTimeout(() => {
          session.send('Page.screencastFrameAck', { sessionId: frameId }).catch(() => {})
        }, wait)
        if (index.length >= maxFrames) resolveOnce('帧数上限')
      })
      await session.send('Page.startScreencast', { format: 'jpeg', quality, maxWidth, everyNthFrame: 1 })
      const reason = await done
      clearTimeout(timer)
      await session.send('Page.stopScreencast').catch(() => {})
      write(`${dir}/index.json`, JSON.stringify({ reason, fps, frames: index }, null, 1))
      console.log(`录制结束(${reason}) ${index.length} 帧 @${fps}fps → ${dir}`)
    } else if (command === 'click') {
      const x = Number(args[0])
      const y = Number(args[1])
      if (!Number.isFinite(x) || !Number.isFinite(y)) throw new Error('click 需要 x y')
      const base = { x, y, button: 'left', clickCount: 1, buttons: 1 }
      await session.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y, buttons: 0 })
      await session.send('Input.dispatchMouseEvent', { ...base, type: 'mousePressed' })
      await new Promise((r) => setTimeout(r, 60))
      await session.send('Input.dispatchMouseEvent', { ...base, type: 'mouseReleased', buttons: 0 })
      console.log(`已点击 (${x}, ${y})`)
    } else if (command === 'cast') {
      const path = args[0] ?? 'data/refs/cast.png'
      await session.send('Page.enable')
      let resolved = false
      const frameReady = new Promise((resolve) => {
        session.on((message) => {
          if (message.method !== 'Page.screencastFrame') return
          const { data, sessionId: frameId, metadata } = message.params
          if (!resolved) {
            resolved = true
            writeFileSync(path, Buffer.from(data, 'base64'))
            resolve(metadata)
          }
          session.send('Page.screencastFrameAck', { sessionId: frameId }).catch(() => {})
        })
      })
      await session.send('Page.startScreencast', { format: 'png', quality: 85, maxWidth: 1280, everyNthFrame: 1 })
      const metadata = await Promise.race([frameReady, new Promise((r) => setTimeout(() => r(null), 8000))])
      await session.send('Page.stopScreencast').catch(() => {})
      console.log(metadata ? `已写入 ${path} ${metadata.deviceWidth}x${metadata.deviceHeight}` : '未收到画面帧')
    } else if (command === 'shotclip') {
      const [path, x, y, width, height, scale] = args
      const shot = await session.send('Page.captureScreenshot', {
        format: 'png',
        fromSurface: true,
        clip: { x: Number(x), y: Number(y), width: Number(width), height: Number(height), scale: Number(scale ?? 1) },
      })
      writeFileSync(path, Buffer.from(shot.data, 'base64'))
      console.log(`已写入 ${path}`)
    } else if (command === 'shot') {
      const path = args[0]
      if (!path) throw new Error('shot 需要输出路径')
      const shot = await session.send('Page.captureScreenshot', { format: 'png' })
      writeFileSync(path, Buffer.from(shot.data, 'base64'))
      console.log(`已写入 ${path}`)
    } else throw new Error(`未知子命令: ${command}`)
  } finally {
    session.close()
  }
}

main().catch((error) => {
  console.error(error.message)
  process.exitCode = 1
})
