import {
  comparePluginVersions, fetchPluginJobs, fetchPlugins, installPlugin, installRemotePlugin,
  pickPluginPackage, pluginStatusText, remotePluginAction, remoteVersionOptions,
  removePlugin as removePluginRequest,
} from "./core/plugins.js"
import { formatBytes } from "./core/app-list.js"

/**
 * 取元素；缺元素时返回 null。
 * @param {Document} documentRef - 页面文档。
 * @param {string} id - 元素 id。
 * @returns {HTMLElement|null} 元素。
 */
function byId(documentRef, id) {
  return documentRef && typeof documentRef.getElementById === "function"
    ? documentRef.getElementById(id)
    : null
}

/**
 * 写状态文案并切换错误色调。
 * @param {HTMLElement|null} node - 状态节点。
 * @param {string} message - 文案。
 * @param {boolean} [isError] - 是否为错误。
 * @returns {void}
 */
function setNote(node, message, isError = false) {
  if (!node) return
  node.textContent = message
  node.hidden = !message
  node.classList.toggle("is-error", isError && Boolean(message))
  node.classList.toggle("is-ok", false)
}

/**
 * 把异常转换为界面文案。
 * @param {unknown} error - 捕获到的异常。
 * @param {string} fallback - 没有可用信息时的兜底。
 * @returns {string} 中文错误文案。
 */
function readableError(error, fallback) {
  const message = error && typeof error.message === "string" ? error.message.trim() : ""
  if (!message) return fallback
  if (/failed to fetch|networkerror|fetch failed|load failed|offline/iu.test(message)) {
    return "连接服务失败，请确认服务仍在运行。"
  }
  return message
}

/**
 * 创建设置里的插件管理面板。
 * @param {{toast?: (message: string) => void, fetchImpl?: typeof fetch,
 *   documentImpl?: Document, confirmImpl?: (message: string) => boolean,
 *   setIntervalImpl?: typeof setInterval, clearIntervalImpl?: typeof clearInterval}} [options] - 依赖注入。
 * @returns {{refresh: () => Promise<void>}} 插件设置控制器。
 */
export function createPluginSettings(options = {}) {
  const documentRef = options.documentImpl || globalThis.document
  const fetchImpl = typeof options.fetchImpl === "function" ? options.fetchImpl : globalThis.fetch
  const toast = typeof options.toast === "function" ? options.toast : () => {}
  const confirm = typeof options.confirmImpl === "function"
    ? options.confirmImpl
    : (message) => typeof globalThis.confirm === "function" && globalThis.confirm(message)
  const setIntervalImpl = typeof options.setIntervalImpl === "function"
    ? options.setIntervalImpl
    : globalThis.setInterval
  const clearIntervalImpl = typeof options.clearIntervalImpl === "function"
    ? options.clearIntervalImpl
    : globalThis.clearInterval
  const el = {
    list: byId(documentRef, "settingsPluginList"),
    repository: byId(documentRef, "settingsPluginRepo"),
    listState: byId(documentRef, "settingsPluginListState"),
    localNote: byId(documentRef, "settingsPluginLocalNote"),
    note: byId(documentRef, "settingsPluginNote"),
    errors: byId(documentRef, "settingsPluginErrors"),
    refresh: byId(documentRef, "settingsPluginRefresh"),
    refreshLabel: byId(documentRef, "settingsPluginRefreshLabel"),
    install: byId(documentRef, "settingsPluginInstall"),
  }
  if (!el.list || !documentRef || typeof documentRef.createElement !== "function") {
    return { refresh: async () => {} }
  }

  let snapshot = { local: false, plugins: [], errors: [], repository: null }
  let hasLoaded = false
  let loadError = ""
  let listLoading = false
  let offlineBusy = false
  let loadPromise = null
  let jobsPollTimer = null
  let jobsPollPromise = null
  let jobsPollError = false
  const selectedVersions = new Map()
  const pendingRemote = new Set()
  const activeJobs = new Map()
  const remoteJobIds = new Map()
  const jobErrors = new Map()
  const operations = new Map()

  function pluginBusy(pluginId) {
    return pendingRemote.has(pluginId) || activeJobs.has(pluginId) || operations.has(pluginId)
  }

  function selectedRemoteVersion(remote) {
    const options = remoteVersionOptions(remote)
    const chosen = selectedVersions.get(remote.id)
    return options.find((item) => item.version === chosen) || options[0] || null
  }

  function versionOptionText(item) {
    let suffix = ""
    if (item.channel === "canary") suffix += "（测试版）"
    if (item.yanked) suffix += "（已撤回）"
    else if (item.compatible !== true) suffix += "（不兼容）"
    return "v" + item.version + suffix
  }

  function updateControls() {
    if (el.install) {
      el.install.disabled = offlineBusy || !hasLoaded || !snapshot.local
      el.install.setAttribute("aria-busy", offlineBusy ? "true" : "false")
    }
    if (el.refresh) {
      el.refresh.disabled = listLoading
      el.refresh.setAttribute("aria-busy", listLoading ? "true" : "false")
    }
    el.list.setAttribute("aria-busy", listLoading || activeJobs.size > 0 ? "true" : "false")
    if (el.localNote) el.localNote.hidden = !hasLoaded || snapshot.local
    el.list.querySelectorAll("button[data-plugin-remove]").forEach((button) => {
      const pluginId = button.dataset.pluginRemove
      const busy = pluginBusy(pluginId)
      button.disabled = busy || !snapshot.local
      button.setAttribute("aria-busy", busy ? "true" : "false")
    })
    el.list.querySelectorAll("button[data-plugin-remote]").forEach((button) => {
      const pluginId = button.dataset.pluginRemote
      const busy = pluginBusy(pluginId)
      button.disabled = busy || !snapshot.local || button.dataset.pluginRemoteDisabled === "true"
      button.setAttribute(
        "aria-busy",
        busy ? "true" : "false",
      )
    })
    if (el.refreshLabel) el.refreshLabel.textContent = listLoading ? "读取中…" : "刷新"
  }

  function addVersion(document, list, label, value) {
    const item = document.createElement("div")
    item.className = "plugin-version"
    const term = document.createElement("dt")
    term.textContent = label
    const description = document.createElement("dd")
    description.textContent = value
    item.appendChild(term)
    item.appendChild(description)
    list.appendChild(item)
  }

  function sourceLabel(source) {
    if (source === "bundled") return "内置"
    if (source === "installed") return "已安装"
    if (source === "dev") return "开发目录"
    return "来源未知"
  }

  function statusState(plugin) {
    if (plugin.pendingRestart && !plugin.installedVersion && plugin.activeSource === "installed") return "removed"
    if (plugin.pendingRestart) return "pending"
    if (plugin.installedVersion && plugin.activeSource === "bundled" &&
      comparePluginVersions(plugin.installedVersion, plugin.bundledVersion) === -1) return "fallback"
    return plugin.activeVersion && plugin.activeSource ? "active" : "idle"
  }

  function phaseLabel(phase) {
    return ({
      checking: "检查版本…",
      downloading: "正在下载",
      verifying: "校验中…",
      installing: "安装中…",
      publishing: "刷新插件状态…",
      done: "安装完成",
      failed: "安装失败",
    })[phase] || "处理中…"
  }

  function renderJobState(item, pluginId) {
    const job = activeJobs.get(pluginId)
    const error = jobErrors.get(pluginId)
    if (!job && !error) return null
    const state = documentRef.createElement("div")
    state.className = "plugin-install-state"
    if (error) {
      state.classList.toggle("is-error", true)
      state.setAttribute("role", "alert")
      state.textContent = error
      return state
    }
    if (!job) return null
    const progress = documentRef.createElement("progress")
    progress.className = "plugin-install-progress"
    progress.setAttribute("aria-label", "插件 " + pluginId + " 安装进度")
    if (job.bytesTotal !== null && job.bytesTotal > 0) {
      progress.max = job.bytesTotal
      progress.value = Math.min(job.bytesDone, job.bytesTotal)
    } else {
      progress.removeAttribute?.("value")
    }
    state.appendChild(progress)
    const detail = documentRef.createElement("p")
    detail.className = "plugin-install-detail"
    if (job.bytesTotal !== null && job.bytesTotal > 0) {
      detail.textContent = "已下载 " + formatBytes(job.bytesDone) + " / " + formatBytes(job.bytesTotal) + "，" + phaseLabel(job.phase)
    } else {
      detail.textContent = phaseLabel(job.phase)
    }
    state.appendChild(detail)
    return state
  }

  function renderPlugin(plugin, remote = null, onlineOnly = false) {
    const item = documentRef.createElement("li")
    item.className = "plugin-item"
    item.dataset.pluginId = plugin.id

    const head = documentRef.createElement("div")
    head.className = "plugin-item-head"
    const identity = documentRef.createElement("div")
    identity.className = "plugin-identity"
    const title = documentRef.createElement("div")
    title.className = "plugin-title-line"
    const name = documentRef.createElement("span")
    name.className = "plugin-name"
    name.textContent = plugin.name
    title.appendChild(name)
    if (remote) {
      const releaseTag = documentRef.createElement("span")
      releaseTag.className = remote.status === "paused"
        ? "tag tag-warning"
        : "tag tag-success"
      releaseTag.textContent = remote.status === "paused"
        ? remote.statusText || "暂停发布"
        : "已发布"
      title.appendChild(releaseTag)
    }
    const id = documentRef.createElement("code")
    id.className = "plugin-id"
    id.textContent = plugin.id
    title.appendChild(id)
    identity.appendChild(title)
    head.appendChild(identity)

    if (plugin.installedVersion) {
      const remove = documentRef.createElement("button")
      remove.type = "button"
      remove.className = "btn btn-quiet"
      remove.dataset.pluginRemove = plugin.id
      remove.textContent = "移除"
      remove.setAttribute("aria-label", "移除插件 " + plugin.name + "（" + plugin.id + "）")
      remove.addEventListener("click", () => { void removePlugin(plugin) })
      head.appendChild(remove)
    }
    item.appendChild(head)

    const status = documentRef.createElement("p")
    status.className = "plugin-status"
    status.textContent = remote?.status === "paused"
      ? (remote.statusText || "暂停发布") + "：" + (remote.statusNote || "该插件当前暂不可安装。")
      : onlineOnly ? "在线插件，可安装" : pluginStatusText(plugin)
    status.setAttribute(
      "data-state",
      remote?.status === "paused" ? "paused" : statusState(plugin),
    )
    item.appendChild(status)

    const versions = documentRef.createElement("dl")
    versions.className = "plugin-versions"
    if (plugin.bundledVersion) {
      addVersion(documentRef, versions, "内置版本", plugin.bundledVersion)
    }
    addVersion(documentRef, versions, "已安装版本", plugin.installedVersion || "未安装")
    addVersion(documentRef, versions, "在线版本", remote ? "v" + remote.version : "未上架")
    const active = plugin.activeVersion
      ? plugin.activeVersion + "（" + sourceLabel(plugin.activeSource) + "）"
      : "未生效"
    addVersion(documentRef, versions, "当前生效", active)
    item.appendChild(versions)

    if (remote) {
      const remoteRow = documentRef.createElement("div")
      remoteRow.className = "plugin-remote"
      const meta = documentRef.createElement("p")
      meta.className = "plugin-remote-meta"
      meta.textContent = remote.notes || "在线仓库中的独立插件版本。"
      remoteRow.appendChild(meta)
      const controls = documentRef.createElement("div")
      controls.className = "plugin-remote-controls"
      const options = remoteVersionOptions(remote)
      const chosen = selectedRemoteVersion(remote)
      if (options.length > 1 && chosen) {
        const picker = documentRef.createElement("label")
        picker.className = "plugin-remote-pick"
        const pickerLabel = documentRef.createElement("span")
        pickerLabel.textContent = "选择版本"
        const select = documentRef.createElement("select")
        select.setAttribute(
          "aria-label",
          "选择「" + plugin.name + "」要安装的版本",
        )
        for (const item of options) {
          const option = documentRef.createElement("option")
          option.value = item.version
          option.textContent = versionOptionText(item)
          option.disabled = item.yanked || item.compatible !== true
          option.selected = item.version === chosen.version
          select.appendChild(option)
        }
        select.value = chosen.version
        select.addEventListener("change", () => {
          selectedVersions.set(plugin.id, select.value)
          render()
        })
        picker.appendChild(pickerLabel)
        picker.appendChild(select)
        controls.appendChild(picker)
      }
      const action = remotePluginAction(plugin, remote, chosen)
      if (action) {
        const button = documentRef.createElement("button")
        button.type = "button"
        button.className = "btn btn-quiet plugin-remote-action"
        button.dataset.pluginRemote = plugin.id
        button.dataset.pluginRemoteDisabled = action.disabled ? "true" : "false"
        button.textContent = action.label
        if (action.reason) {
          button.title = action.reason
          button.setAttribute("aria-label", action.label + "（" + action.reason + "）")
          meta.textContent += " " + action.reason
        } else {
          button.setAttribute("aria-label", action.label + "「" + plugin.name + "」")
        }
        button.addEventListener("click", () => { void installRemote(plugin, remote) })
        controls.appendChild(button)
      }
      remoteRow.appendChild(controls)
      const jobState = renderJobState(item, plugin.id)
      if (jobState) remoteRow.appendChild(jobState)
      item.appendChild(remoteRow)
    }
    return item
  }

  function renderRepository() {
    if (!el.repository) return
    const repository = snapshot.repository
    if (!repository) {
      if (hasLoaded) {
        el.repository.textContent = "在线插件仓库未装配。"
      } else if (loadError) {
        el.repository.textContent = "在线插件仓库信息读取失败。"
      } else {
        el.repository.textContent = "正在读取在线插件仓库…"
      }
      el.repository.classList.toggle("is-error", false)
      el.repository.classList.toggle("is-stale", false)
      return
    }
    const time = repository.fetchedAt ? "读取时间：" + repository.fetchedAt : "尚无成功读取记录"
    let status = time
    if (repository.stale && repository.error) {
      status = "使用上次成功读取的清单；刷新失败：" + repository.error + "（" + time + "）"
    } else if (repository.error) {
      status = "读取失败：" + repository.error + "（" + time + "）"
    } else if (repository.stale) {
      status = "当前使用上次读取的清单（" + time + "）"
    }
    el.repository.textContent = "仓库：" + repository.url + "\n" + status
    el.repository.classList.toggle("is-error", Boolean(repository.error))
    el.repository.classList.toggle("is-stale", repository.stale)
  }

  function render() {
    el.list.textContent = ""
    renderRepository()
    const fragment = documentRef.createDocumentFragment
      ? documentRef.createDocumentFragment()
      : null
    const local = new Map(snapshot.plugins.map((plugin) => [plugin.id, plugin]))
    const remote = new Map((snapshot.repository?.plugins || []).map((plugin) => [plugin.id, plugin]))
    const ids = [...new Set([...local.keys(), ...remote.keys()])].sort()
    for (const id of ids) {
      const online = remote.get(id) || null
      const existing = local.get(id)
      const plugin = existing || {
        id,
        name: online.name,
        bundledVersion: null,
        installedVersion: null,
        activeVersion: null,
        activeSource: null,
        pendingRestart: false,
        note: null,
      }
      const item = renderPlugin(plugin, online, !existing && Boolean(online))
      if (fragment) fragment.appendChild(item)
      else el.list.appendChild(item)
    }
    if (fragment) el.list.appendChild(fragment)

    if (el.errors) {
      el.errors.textContent = ""
      el.errors.hidden = snapshot.errors.length === 0
      for (const message of snapshot.errors) {
        const item = documentRef.createElement("li")
        item.textContent = message
        el.errors.appendChild(item)
      }
    }
    if (el.listState) {
      if (listLoading) {
        el.listState.textContent = "正在读取插件列表…"
        el.listState.hidden = false
      } else if (loadError) {
        el.listState.textContent = hasLoaded
          ? "插件列表刷新失败，显示上次读取结果。"
          : "插件列表读取失败，请重试。"
        el.listState.hidden = false
      } else if (!hasLoaded) {
        el.listState.textContent = "打开此页后读取插件列表。"
        el.listState.hidden = false
      } else if (!snapshot.plugins.some(
        (plugin) => plugin.installedVersion || plugin.activeVersion || plugin.bundledVersion,
      )) {
        el.listState.textContent = "尚未安装任何插件。"
        el.listState.hidden = false
      } else {
        el.listState.textContent = ""
        el.listState.hidden = true
      }
    }
    updateControls()
  }

  function renderJobStates() {
    for (const item of Array.from(el.list.children)) {
      const pluginId = item.dataset?.pluginId
      if (!pluginId) continue
      const remoteRow = item.children.find
        ? item.children.find((child) => child.className === "plugin-remote")
        : Array.from(item.children).find((child) => child.className === "plugin-remote")
      if (!remoteRow) continue
      for (const child of Array.from(remoteRow.children)) {
        if (String(child.className || "").split(/\s+/u).includes("plugin-install-state")) {
          remoteRow.removeChild(child)
        }
      }
      const state = renderJobState(item, pluginId)
      if (state) remoteRow.appendChild(state)
    }
    updateControls()
  }

  async function refresh(force = false, syncJobs = true) {
    if (loadPromise) return loadPromise
    listLoading = true
    setNote(el.note, "")
    render()
    loadPromise = (async () => {
      try {
        snapshot = await fetchPlugins(fetchImpl, force)
        hasLoaded = true
        loadError = ""
        setNote(el.note, "")
      } catch (error) {
        const message = readableError(error, "插件列表读取失败，请重试。")
        loadError = message
        setNote(el.note, message, true)
      } finally {
        listLoading = false
        loadPromise = null
        render()
        if (syncJobs && snapshot.local) await pollJobs()
      }
    })()
    return loadPromise
  }

  async function refreshAfterOperation(success) {
    updateControls()
    if (success) await refresh()
  }

  async function installPackage() {
    if (offlineBusy || listLoading || !hasLoaded || !snapshot.local) return
    offlineBusy = true
    setNote(el.note, "")
    if (el.install) el.install.textContent = "正在选择…"
    updateControls()
    let refreshAfter = false
    try {
      const path = await pickPluginPackage(fetchImpl)
      if (!path) return
      if (el.install) el.install.textContent = "正在安装…"
      const result = await installPlugin(path, fetchImpl)
      toast(
        "离线插件「" + result.id + "」v" + result.version + " 已安装并通过签名验证，" +
        "立即生效；刷新页面后片库会列出该游戏。",
      )
      refreshAfter = true
    } catch (error) {
      setNote(el.note, readableError(error, "插件安装失败。"), true)
    } finally {
      if (el.install) el.install.textContent = "离线导入…"
      offlineBusy = false
      await refreshAfterOperation(refreshAfter)
    }
  }

  async function pollJobs() {
    if (jobsPollPromise) return jobsPollPromise
    jobsPollPromise = (async () => {
      try {
        const jobs = await fetchPluginJobs(fetchImpl)
        const seen = new Set()
        let hasTerminal = false
        for (const job of jobs) {
          if (pendingRemote.has(job.pluginId) && !remoteJobIds.has(job.pluginId)) continue
          if (seen.has(job.pluginId)) continue
          const expectedId = remoteJobIds.get(job.pluginId)
          if (expectedId && expectedId !== job.id) continue
          seen.add(job.pluginId)
          const wasPending = pendingRemote.has(job.pluginId)
          remoteJobIds.set(job.pluginId, job.id)
          if (job.state === "running") {
            activeJobs.set(job.pluginId, job)
            jobErrors.delete(job.pluginId)
            pendingRemote.add(job.pluginId)
          } else {
            activeJobs.delete(job.pluginId)
            pendingRemote.delete(job.pluginId)
            remoteJobIds.delete(job.pluginId)
            hasTerminal = hasTerminal || wasPending
            if (job.state === "done") {
              jobErrors.delete(job.pluginId)
              if (wasPending) {
                toast("插件「" + job.pluginId + "」v" + job.version + " 已从插件仓库安装并立即生效；刷新页面后片库会列出该游戏。")
              }
            } else {
              jobErrors.set(job.pluginId, job.error || "在线插件安装失败。")
            }
          }
        }
        for (const pluginId of pendingRemote) {
          if (seen.has(pluginId) || activeJobs.has(pluginId)) continue
          activeJobs.set(pluginId, {
            pluginId,
            state: "running",
            phase: "checking",
            bytesDone: 0,
            bytesTotal: null,
          })
        }
        if (jobsPollError) {
          jobsPollError = false
          setNote(el.note, "")
        }
        renderJobStates()
        if (hasTerminal) await refresh(false, false)
      } catch (error) {
        for (const pluginId of pendingRemote) {
          if (!activeJobs.has(pluginId)) {
            activeJobs.set(pluginId, {
              pluginId,
              state: "running",
              phase: "checking",
              bytesDone: 0,
              bytesTotal: null,
            })
          }
        }
        jobsPollError = true
        setNote(el.note, readableError(error, "插件安装状态读取失败。"), true)
        renderJobStates()
      } finally {
        jobsPollPromise = null
        if (pendingRemote.size === 0 && jobsPollTimer !== null) {
          clearIntervalImpl(jobsPollTimer)
          jobsPollTimer = null
        } else if (pendingRemote.size > 0 && jobsPollTimer === null) {
          jobsPollTimer = setIntervalImpl(() => { void pollJobs() }, 750)
        }
      }
    })()
    return jobsPollPromise
  }

  function startJobsPolling() {
    if (jobsPollTimer !== null || typeof setIntervalImpl !== "function") return
    void pollJobs()
    jobsPollTimer = setIntervalImpl(() => { void pollJobs() }, 750)
  }

  async function installRemote(plugin, remote) {
    if (listLoading || pluginBusy(plugin.id) || !hasLoaded || !snapshot.local) return
    const target = selectedRemoteVersion(remote)
    if (!target) return
    const action = remotePluginAction(plugin, remote, target)
    if (!action || action.disabled) return
    pendingRemote.add(plugin.id)
    jobErrors.delete(plugin.id)
    activeJobs.set(plugin.id, {
      pluginId: plugin.id,
      state: "running",
      phase: "checking",
      bytesDone: 0,
      bytesTotal: null,
    })
    setNote(el.note, "")
    renderJobStates()
    try {
      const result = await installRemotePlugin(plugin.id, target.version, fetchImpl)
      remoteJobIds.set(plugin.id, result.job.id)
      startJobsPolling()
    } catch (error) {
      pendingRemote.delete(plugin.id)
      activeJobs.delete(plugin.id)
      remoteJobIds.delete(plugin.id)
      jobErrors.set(plugin.id, readableError(error, "在线插件安装失败。"))
      renderJobStates()
    }
  }

  async function removePlugin(plugin) {
    if (listLoading || pluginBusy(plugin.id) || !hasLoaded || !snapshot.local || !plugin.installedVersion) return
    const afterRestart = plugin.bundledVersion
      ? "移除后将恢复内置版本。"
      : "移除后不再加载这个插件。"
    const message = "确定移除「" + plugin.name + "」？" + afterRestart
    if (!confirm(message)) return
    operations.set(plugin.id, "remove")
    setNote(el.note, "")
    updateControls()
    let refreshAfter = false
    try {
      const result = await removePluginRequest(plugin.id, fetchImpl)
      toast("已移除插件「" + result.id + "」，" + afterRestart + "刷新页面后生效。")
      refreshAfter = true
    } catch (error) {
      setNote(el.note, readableError(error, "插件移除失败。"), true)
    } finally {
      operations.delete(plugin.id)
      await refreshAfterOperation(refreshAfter)
      const drawer = byId(documentRef, "drawer")
      if (refreshAfter && el.install && (!drawer || drawer.hidden === false) &&
        typeof el.install.focus === "function") {
        el.install.focus()
      }
    }
  }

  if (el.refresh) el.refresh.addEventListener("click", () => { void refresh(true) })
  if (el.install) el.install.addEventListener("click", () => { void installPackage() })
  render()
  return { refresh }
}
