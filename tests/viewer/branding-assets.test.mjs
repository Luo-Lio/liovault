import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const viewer = resolve(here, '../../viewer')
const assets = join(viewer, 'app/assets/games')

// 品牌图随插件走：主程序只保留通用页面壳资源。
const pluginGames = ['tskx', 'aoharu', 'dotabyss']
const brandPath = /^app\/assets\/games\/([a-z][a-z0-9_-]*)\/([A-Za-z0-9._-]+)$/u

// 游戏页已随插件迁出主仓；这里只检查主程序自己的页面与样式。
const sources = [
  'index.html',
  'app/pages/login/index.html',
  'app/pages/login/style.css',
  'app/pages/panel/index.html',
  'app/pages/panel/style.css',
  'app/home.css',
]

test('主程序不再保存游戏品牌资源', () => {
  for (const game of pluginGames) {
    assert.ok(!existsSync(join(assets, game)), `主程序不应再包含 ${game} 品牌图`)
  }
})

test('页面与样式把品牌资源指向插件观看层路径', () => {
  const refs = []
  for (const source of sources) {
    const path = join(viewer, source)
    const text = readFileSync(path, 'utf8')
    for (const match of text.matchAll(/(?:src|href)="(\/app\/assets\/games\/[^"]+)"/gu)) {
      refs.push({ source, url: match[1].slice(1) })
    }
    for (const match of text.matchAll(/url\("([^"]+)"\)/gu)) {
      if (!match[1].includes('assets/games/')) continue
      refs.push({ source, url: resolve(dirname(path), match[1]).slice(viewer.length + 1).replaceAll('\\', '/') })
    }
  }
  assert.ok(refs.length > 0, '没有找到任何品牌资源引用')
  for (const ref of refs) {
    assert.match(ref.url, brandPath, `${ref.source} 的品牌资源路径不在插件观看层: ${ref.url}`)
  }
})

test('主页卡片列表图标指向插件品牌目录', () => {
  const html = readFileSync(join(viewer, 'index.html'), 'utf8')
  const refs = [...html.matchAll(/class="cover-icon" src="([^"]+)"/gu)].map((match) => match[1])
  assert.ok(refs.length > 0, '主页卡片列表没有图标引用')
  for (const ref of refs) {
    assert.match(ref, brandPath, `图标路径不在插件品牌目录: ${ref}`)
  }
})

test('缺省图标路径按游戏 id 生成，不在共享目录写死游戏', () => {
  const js = readFileSync(join(viewer, 'app/core/game-catalog.js'), 'utf8')
  assert.match(js, /app\/assets\/games\/\$\{game\.id\}\/icon\.png/u)
  assert.doesNotMatch(js, /\b(?:tskx|aoharu|dotabyss)\b/u)
})

test('主页静态卡片在注册前保持隐藏，避免请求未安装插件的品牌图', () => {
  const html = readFileSync(join(viewer, 'index.html'), 'utf8')
  for (const id of pluginGames) {
    const match = html.match(new RegExp(`<a class="game"[^>]*data-game-id="${id}"[^>]*>`, 'u'))
    assert.ok(match, `缺少静态卡片 ${id}`)
    assert.match(match[0], /\bhidden\b/u, `静态卡片 ${id} 应在注册前隐藏`)
  }
  const js = readFileSync(join(viewer, 'app/home.js'), 'utf8')
  assert.match(
    js,
    /if \(!registered\[card\.dataset\.gameId\]\) card\.remove\(\);\s*else card\.hidden = false;/u,
  )
})

test('旧品牌资源路径已清理', () => {
  for (const source of sources) {
    const text = readFileSync(join(viewer, source), 'utf8')
    assert.ok(
      !/assets\/(?:aoharu-cover\.jpg|aoharu-icon\.png|dotabyss-logo\.webp|dotabyss\.ico)/.test(text),
      `${source} 仍有旧资源路径`,
    )
  }
})

test('登录页沿用主页品牌标记与暖色，不再使用旧图标和旧文案', () => {
  const html = readFileSync(join(viewer, 'app/pages/login/index.html'), 'utf8')
  const css = readFileSync(join(viewer, 'app/pages/login/style.css'), 'utf8')
  assert.match(html, /class="gate-mark"[^>]*viewBox="0 0 64 64"/u)
  assert.match(html, /stroke="#e9a43c"/u)
  assert.match(html, /进入片库/u)
  assert.match(html, /设置「连接」/u)
  assert.doesNotMatch(html, /本地故事库/u)
  assert.doesNotMatch(html, /控制面板/u)
  assert.doesNotMatch(html, /M4 5\.5h12/u)
  assert.match(css, /--accent: #e9a43c/u)
  assert.doesNotMatch(css, /#3cc9d8|--signal/u)
})

test('控制面板沿用主页品牌图标，不再使用旧深蓝图标', () => {
  const html = readFileSync(join(viewer, 'app/pages/panel/index.html'), 'utf8')
  const icon = html.match(/<link rel="icon" href="data:image\/svg\+xml,([^"]+)"/u)
  assert.ok(icon, '控制面板应有内联 favicon')
  assert.match(icon[1], /%23e9a43c/u, '图标应使用品牌琥珀色')
  assert.match(icon[1], /%2312100e/u, '图标应使用品牌深色底')
  assert.doesNotMatch(icon[1], /%23000d4d|%2300d4ff/u, '不应残留旧深蓝/青色图标')
})

test('通用页面以绝对路径引用各自的页面资源', () => {
  for (const page of ['login', 'panel']) {
    const html = readFileSync(join(viewer, `app/pages/${page}/index.html`), 'utf8')
    assert.ok(html.includes(`href="/app/pages/${page}/style.css"`), `${page} 样式路径应为绝对路径`)
    assert.ok(html.includes(`src="/app/pages/${page}/page.js"`), `${page} 脚本路径应为绝对路径`)
  }
})
