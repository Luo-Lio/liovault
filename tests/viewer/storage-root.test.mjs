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
