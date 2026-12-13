import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')
const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')

test('主页:管理入口先隐藏,非本机显示退出', () => {
  assert.match(html, /id="navSettings" hidden/u)
  assert.match(html, /class="nav-item" type="button" id="navLogout" hidden>退出<\/button>/u)
  assert.match(html, /id="tasksBtn"[^>]*hidden/u)
  assert.match(html, /id="addBtn"[^>]*hidden/u)
  assert.match(html, /id="updateBtn"[^>]*hidden/u)
  assert.match(html, /id="updateBtn"[^>]*aria-controls="updatePrompt"/u)

  assert.match(js, /if \(navSettings\) navSettings\.hidden = !sessionIsLocal;/u)
  assert.match(js, /if \(navLogout\) navLogout\.hidden = sessionIsLocal;/u)
  assert.match(js, /if \(addButton\) addButton\.hidden = !sessionIsLocal;/u)
  assert.match(js, /if \(taskButton\) taskButton\.hidden = !sessionIsLocal;/u)
  assert.match(js, /root\.dataset\.remote = sessionIsLocal \? "0" : "1";/u)
  assert.match(js, /function isUninstallEligible\(card, stats\) \{[\s\S]*?stats\.available === true;/u)
  assert.match(js, /var show = isUninstallEligible\(card, stats\);/u)
  assert.match(js, /if \(sessionIsLocal && IMPORT_GAMES\[app\.id\]\)/u)
  assert.match(js, /function cancelTask\(id, button\) \{\s*if \(!sessionIsLocal\) return;/u)
  assert.match(css, /@media \(max-width: 640px\)[\s\S]*?\.nav-item#navLogout \{[^}]*font-size: 12\.5px;/u)
})

test('主页:启动只读取一次会话,非本机不请求管理数据', () => {
  assert.equal((js.match(/fetch\("\/api\/session"/gu) || []).length, 1)
  assert.match(js, /if \(sessionLocalPromise\) return sessionLocalPromise;/u)
  assert.match(js, /isLocal: readSessionLocal/u)
  assert.match(js, /credentials: "same-origin"[\s\S]*?return !!\(doc && doc\.local === true\);[\s\S]*?catch\(function \(\) \{ return false; \}\)/u)
  assert.match(js, /readSessionLocal\(\)\.then\(function \(isLocal\) \{\s*if \(!isLocal\) return;\s*updateCenter = createUpdateCenter\(\{[^}]*\}\);\s*loadPanelInfo\(\);\s*loadLocation\(\);\s*loadTasks\(\);\s*\}\);/u)
  assert.match(js, /function loadTasks\(\) \{\s*if \(!sessionIsLocal\) return Promise\.resolve\(\);/u)
  assert.match(js, /function loadSettingsForms\(\) \{\s*if \(!sessionIsLocal\) return Promise\.resolve\(\);/u)
  assert.match(js, /function loadPanelInfo\(\) \{\s*if \(!sessionIsLocal\) return Promise\.resolve\(\);/u)
  assert.match(js, /function openSettings\(opener\) \{\s*if \(!sessionIsLocal\) return;/u)
  assert.match(js, /function openTasks\(opener\) \{\s*if \(!sessionIsLocal\) return;/u)
})

test('主页:退出使用同源 POST,请求失败也前往登录页', () => {
  const logout = js.match(/function logout\(event\) \{[\s\S]*?\n  \}/u)?.[0] || ''
  assert.match(logout, /fetch\("\/api\/auth\/logout", \{\s*method: "POST",\s*credentials: "same-origin"\s*\}\)/u)
  assert.match(logout, /window\.location\.assign\("\/login"\);/u)
  assert.match(logout, /\.then\(goToLogin, goToLogin\);/u)
  assert.doesNotMatch(logout, /console\.(?:log|info|warn|error)/u)
})

test('主页:会话判定复用同一请求,仅明确的本机会话显示管理入口', async () => {
  const source = js.match(/function readSessionLocal\(\) \{[\s\S]*?\n  \}/u)[0]
  for (const scenario of [
    { response: { local: true }, local: true },
    { response: { local: false }, local: false },
    { response: {}, local: false },
    { response: null, local: false },
    { response: { local: 'true' }, local: false },
    { httpError: true, local: false },
    { networkError: true, local: false },
    { jsonError: true, local: false },
  ]) {
    const elements = Object.fromEntries(
      ['#navSettings', '#navLogout', '#addBtn', '#tasksBtn'].map(id => [id, { hidden: true }]),
    )
    const root = { dataset: {} }
    const requests = []
    const uninstallCalls = []
    const card = { dataset: { gameId: 'game' } }
    const stats = { available: true }
    const readSessionLocal = runInNewContext(`
      var sessionLocalPromise = null;
      var sessionIsLocal = false;
      ${source}
      readSessionLocal;
    `, {
      root,
      $: id => elements[id],
      gameCards: () => [card],
      statsById: { game: stats },
      syncUninstallEntry: (entry, value) => uninstallCalls.push([entry, value]),
      syncStorageUninstallEntry() {},
      fetch: async (url, options) => {
        requests.push({ url, options })
        if (scenario.networkError) throw new Error('网络失败')
        return {
          ok: !scenario.httpError,
          json: async () => {
            if (scenario.jsonError) throw new SyntaxError('无效 JSON')
            return scenario.response
          },
        }
      },
    })
    const pending = readSessionLocal()
    assert.equal(readSessionLocal(), pending)
    assert.equal(await pending, scenario.local)
    assert.equal(await readSessionLocal(), scenario.local)
    assert.equal(requests.length, 1)
    assert.equal(requests[0].url, '/api/session')
    assert.equal(requests[0].options.credentials, 'same-origin')
    assert.equal(requests[0].options.cache, 'no-store')
    assert.equal(root.dataset.remote, scenario.local ? '0' : '1')
    assert.equal(elements['#navSettings'].hidden, !scenario.local)
    assert.equal(elements['#addBtn'].hidden, !scenario.local)
    assert.equal(elements['#tasksBtn'].hidden, !scenario.local)
    assert.equal(elements['#navLogout'].hidden, scenario.local)
    assert.deepEqual(uninstallCalls, [[card, stats]])
  }
})

test('主页:退出在请求期间只提交一次,无论响应如何都进入登录页', async () => {
  const source = js.match(/function logout\(event\) \{[\s\S]*?\n  \}/u)[0]
  for (const result of ['success', 'http-error', 'network-error']) {
    const requests = []
    const redirects = []
    const button = { hidden: true, disabled: false }
    let resolveRequest
    let rejectRequest
    const response = new Promise((resolve, reject) => {
      resolveRequest = resolve
      rejectRequest = reject
    })
    const logout = runInNewContext(`${source}\nlogout;`, {
      fetch: (url, options) => {
        requests.push({ url, options })
        return response
      },
      window: { location: { assign: url => redirects.push(url) } },
    })
    const event = { currentTarget: button }
    logout(event)
    assert.equal(requests.length, 0)
    button.hidden = false
    logout(event)
    logout(event)
    assert.equal(button.disabled, true)
    assert.equal(requests.length, 1)
    assert.equal(requests[0].url, '/api/auth/logout')
    assert.equal(requests[0].options.method, 'POST')
    assert.equal(requests[0].options.credentials, 'same-origin')
    assert.deepEqual(redirects, [])
    if (result === 'network-error') rejectRequest(new Error('网络失败'))
    else resolveRequest({ ok: result === 'success' })
    await new Promise(setImmediate)
    assert.deepEqual(redirects, ['/login'])
  }
})

test('主页:导航变更后设置抽屉结构保持完整', () => {
  assert.match(html, /<div class="modal settings-modal" id="drawer" role="dialog"[^>]*>/u)
  assert.match(html, /id="drawer"[\s\S]*?<div class="settings-body">[\s\S]*?<nav class="settings-nav" aria-label="设置分类">[\s\S]*?<div class="settings-content">/u)
  assert.match(html, /id="settingsSessionHint"[\s\S]*?id="settingsLogoutBtn"/u)
})
