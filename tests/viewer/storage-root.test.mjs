import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')

test('存储面板:显示存储根及其用途说明', () => {
  assert.match(html, /id="storageRootPath">读取中…<\/code>/u)
  assert.match(html, /id="storageRootMeta">资源、清单、缓存、插件与更新<\/div>/u)
  const storagePanel = html.match(/<section class="settings-section" data-panel="storage"[\s\S]*?<\/section>/u)?.[0]
  assert.ok(storagePanel)
  assert.match(storagePanel, /库根只存游戏资源；清单、缓存、报告、插件与程序更新在存储根下/u)
  assert.match(storagePanel, /设置、任务记录和日志仍在系统用户目录/u)
  assert.match(storagePanel, /只把库资源复制到新目录[\s\S]*?不搬存储根下的 data、plugins、updates/u)
  assert.match(storagePanel, /接管一个已有库的资源目录[\s\S]*?不导入存储根下的 data、plugins、updates/u)
})

test('存储根迁移:路径旁有本机迁移入口', () => {
  const rootBox = html.match(/<div class="path-box path-box-root">[\s\S]*?\n        <\/div>/u)?.[0]
  assert.ok(rootBox)
  assert.match(rootBox, /id="storageRootPath"[\s\S]*?id="storageRootMigrateBtn"[^>]*>迁移存储根/u)
  assert.match(js, /function requestStorageRootMigration\(\) \{\s*if \(!sessionIsLocal \|\| storageBusy\) return Promise\.resolve\(\);/u)
})

test('存储根迁移:目录选择取消时不提交', async () => {
  const requestSource = js.match(/function requestStorageRootMigration\(\) \{[\s\S]*?\n  \}/u)?.[0]
  assert.ok(requestSource)
  let submitted = false
  let confirmed = false
  const request = runInNewContext(`${requestSource}\nrequestStorageRootMigration;`, {
    sessionIsLocal: true,
    storageBusy: false,
    pickDirectory: async () => '',
    window: { confirm: () => { confirmed = true; return true } },
    startStorageRootMigration: () => { submitted = true },
    storageJobNote: null,
  })

  await request()

  assert.equal(confirmed, false)
  assert.equal(submitted, false)
})

test('存储根迁移:确认后向专用接口提交所选路径', async () => {
  const errorSource = js.match(/function storageResponseError\(response\) \{[\s\S]*?\n  \}/u)?.[0]
  const startSource = js.match(/function startStorageRootMigration\(path\) \{[\s\S]*?\n  \}/u)?.[0]
  const requestSource = js.match(/function requestStorageRootMigration\(\) \{[\s\S]*?\n  \}/u)?.[0]
  assert.ok(errorSource)
  assert.ok(startSource)
  assert.ok(requestSource)
  const target = 'D:\\LioVault-next'
  const requests = []
  let confirmation = ''
  const note = { textContent: '', classList: { add() {}, remove() {} } }
  const request = runInNewContext(
    `${errorSource}\n${startSource}\n${requestSource}\nrequestStorageRootMigration;`,
    {
      sessionIsLocal: true,
      storageBusy: false,
      pickDirectory: async () => target,
      window: { confirm: message => { confirmation = message; return true } },
      setStorageBusy() {},
      storageJobNote: note,
      fetch: async (url, options) => {
        requests.push({ url, options })
        return { ok: true, json: async () => ({ kind: 'storage-migrate', state: 'running' }) }
      },
      renderJob() {},
      pollJob() {},
    },
  )

  await request()

  assert.match(confirmation, /资源库、data、plugins 和 updates 复制到所选位置/u)
  assert.match(confirmation, /关闭并重新打开程序才会生效/u)
  assert.match(confirmation, /旧目录不会删除/u)
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, '/api/library/storage-migrate')
  assert.equal(requests[0].options.method, 'POST')
  assert.deepEqual(JSON.parse(requests[0].options.body), { target })
})

test('存储根迁移:完成且需要重启时显示明确提示', () => {
  const renderJobSource = js.match(/function renderJob\(job\) \{[\s\S]*?\n  \}/u)?.[0]
  assert.ok(renderJobSource)
  const note = {
    textContent: '',
    classList: { toggle() {} },
  }
  const rootButton = { disabled: false }
  runInNewContext(`${renderJobSource}\nrenderJob(job);`, {
    job: { kind: 'storage-migrate', state: 'done', restartRequired: true },
    locationJob: null,
    storageJobNote: note,
    storageRootMigrateBtn: rootButton,
    setStorageBusy() {},
  })

  assert.equal(note.textContent, '已迁移完成，请关闭并重新打开程序后生效')
  assert.equal(rootButton.disabled, true)
})

test('设置文档:复用已有响应并兼容缺失的 storageRoot', () => {
  assert.match(js, /var storageRootPath = \$\("#storageRootPath"\);/u)
  const applySettingsDoc = js.match(/function applySettingsDoc\(doc\) \{[\s\S]*?\n  \}/u)?.[0]
  assert.ok(applySettingsDoc)
  assert.match(applySettingsDoc, /storageRootPath\.textContent = doc\.storageRoot \? doc\.storageRoot : "未设置（旧版布局）";/u)

  function applySettings(doc) {
    return runInNewContext(`${applySettingsDoc}\napplySettingsDoc(doc); storageRootPath.textContent;`, {
      doc,
      storageRootPath: { textContent: '' },
      workersText: () => '',
      retentionText: () => '',
      settingsWorkers: null,
      tasksWorkers: null,
      settingsRetention: null,
      tasksRetention: null,
      tasksRetentionNote: { textContent: '' },
      tasksRetentionDays: 7,
    })
  }

  assert.equal(applySettings({ storageRoot: 'D:/LioVault' }), 'D:/LioVault')
  assert.equal(applySettings({ storageRoot: '' }), '未设置（旧版布局）')
  assert.equal(applySettings({}), '未设置（旧版布局）')
})
