import assert from 'node:assert/strict'
import test from 'node:test'
import { assetResolver, audioResolver } from '../../viewer/app/core/stage-assets.js'
import * as stageAssets from '../../viewer/app/core/stage-assets.js'

// tests/viewer/stage-assets.test.mjs

/** @param {string} key @param {string} role @returns {object} 单文件索引条目。 */
function entry(key, role) {
  return { key, files: [{ path: `assets/${key.split('/').at(-1)}`, role, bytes: 1, sha256: 'a'.repeat(64) }] }
}

test('角色名补充:没有角色剧情的角色也能按图鉴名找到立绘', () => {
  const skel = entry('Assets/Characters/ch_1006001/ch_1006001_m1.skel.bytes', 'skel')
  const atlas = entry('Assets/Characters/ch_1006001/ch_1006001_m1.atlas.txt', 'atlas')
  const texture = entry('Assets/Characters/ch_1006001/ch_1006001_m1.png', 'texture')
  const role = {
    id: '1006001',
    key: '1006001_m1',
    variant: 'm1',
    chapters: [],
    portrait: { skel, atlas, textures: [texture] },
  }
  const index = { entries: [skel, atlas, texture] }
  const catalog = { chara: { roles: [role] } }

  assert.equal(assetResolver(index, '/lib/', catalog, new Map()).characterOf('クロト-戦闘服'), null)
  const resolver = assetResolver(index, '/lib/', catalog, new Map(), undefined, new Map([['1006001', 'クロト']]))
  const hit = resolver.characterOf('クロト-戦闘服')
  assert.equal(hit.role, role)
  assert.match(hit.urls.skel, /ch_1006001_m1\.skel\.bytes$/u)
})

test('角色名匹配:服装后缀不改变角色基础名', () => {
  assert.equal(typeof stageAssets.characterBaseName, 'function')
  assert.equal(stageAssets.characterBaseName(' ソフィア-制服 '), 'ソフィア')
  assert.equal(stageAssets.characterBaseName('ソフィア-戦闘服'), 'ソフィア')
  assert.equal(stageAssets.characterBaseName('クロト'), 'クロト')
  assert.equal(stageAssets.characterBaseName(''), '')
})

test('精灵解析:导出名带空格后缀的骨架按剧本短名命中(AE_0141_ all → AE_0141)', () => {
  // TSKX 的 wipe 转场骨架导出名是 ``AE_0141_ all.*``,剧本 sprite 行写的是 ``AE_0141``
  const skel = entry('Assets/AssetBundles/Adventure/Spine/AE_0141/AE_0141_ all.skel.bytes', 'skel')
  const atlas = entry('Assets/AssetBundles/Adventure/Spine/AE_0141/AE_0141_ all.atlas.txt', 'atlas')
  const texture = entry('Assets/AssetBundles/Adventure/Spine/AE_0141/AE_0141_ all.png', 'texture')
  const resolver = assetResolver({ entries: [skel, atlas, texture] }, '/lib/', { chara: { roles: [] } }, new Map())

  const hit = resolver.spriteOf('AE_0141')
  assert.ok(hit, '短名应通过空格别名命中骨架三件套')
  assert.equal(hit.kind, 'spine')
  assert.match(hit.urls.skel, /AE_0141_%20all\.skel\.bytes$/u)
  // 真名存在时别名不得遮盖:同名真实素材永远优先
  const real = entry('Assets/Spine/X/X.png', 'texture')
  const shadowed = assetResolver({ entries: [skel, atlas, texture, real] }, '/lib/', { chara: { roles: [] } }, new Map())
  assert.equal(shadowed.spriteOf('X').kind, 'image')
  assert.equal(shadowed.spriteOf('Y'), null)
})

test('精灵解析:剧本名比导出名多一个数字后缀时按目录基名命中(AE_0181_1 → AE_0181)', () => {
  const skel = entry('Assets/AssetBundles/Adventure/Spine/AE_0181/AE_0181.skel.bytes', 'skel')
  const atlas = entry('Assets/AssetBundles/Adventure/Spine/AE_0181/AE_0181.atlas.txt', 'atlas')
  const texture = entry('Assets/AssetBundles/Adventure/Spine/AE_0181/AE_0181.png', 'texture')
  const resolver = assetResolver({ entries: [skel, atlas, texture] }, '/lib/', { chara: { roles: [] } }, new Map())

  for (const name of ['AE_0181_1', 'AE_0181_2']) {
    const hit = resolver.spriteOf(name)
    assert.ok(hit, name)
    assert.equal(hit.kind, 'spine')
    assert.match(hit.urls.skel, /AE_0181\.skel\.bytes$/u)
  }
  // 去掉数字后缀仍是别的目录里的素材时不许兜底,避免把无关骨架当替身。
  const other = entry('Assets/AssetBundles/Adventure/Spine/Other/Other.png', 'texture')
  const strict = assetResolver({ entries: [other] }, '/lib/', { chara: { roles: [] } }, new Map())
  assert.equal(strict.spriteOf('AE_0181_1'), null)
})

test('精灵解析:剧本大写 STILL_031 命中库里小写 still_031.png', () => {
  const image = entry('Assets/AssetBundles/Sprites/PictureBook/Still/still_031.png', 'texture')
  const resolver = assetResolver({ entries: [image] }, '/lib/', { chara: { roles: [] } }, new Map())

  const hit = resolver.spriteOf('STILL_031')
  assert.ok(hit, '大写剧本名应命中小写文件名')
  assert.equal(hit.kind, 'image')
  assert.match(hit.url, /still_031\.png$/u)
})

test('精灵解析:大小写兜底遇同名多份时不猜', () => {
  const still = entry('Assets/AssetBundles/Sprites/PictureBook/Still/STILL_031.png', 'texture')
  const background = entry('Assets/AssetBundles/Sprites/Bg/still_031.png', 'texture')
  const resolver = assetResolver({ entries: [still, background] }, '/lib/', { chara: { roles: [] } }, new Map())

  assert.equal(resolver.spriteOf('Still_031'), null)
})

test('精灵解析:导出名带变体序号时按目录名命中(AE_0090_50 → AE_0090)', () => {
  const skel = entry('Assets/AssetBundles/Adventure/Spine/AE_0090/AE_0090_50.skel.bytes', 'skel')
  const atlas = entry('Assets/AssetBundles/Adventure/Spine/AE_0090/AE_0090_50.atlas.txt', 'atlas')
  const texture = entry('Assets/AssetBundles/Adventure/Spine/AE_0090/AE_0090_50.png', 'texture')
  const resolver = assetResolver({ entries: [skel, atlas, texture] }, '/lib/', { chara: { roles: [] } }, new Map())

  const hit = resolver.spriteOf('AE_0090')
  assert.ok(hit)
  assert.match(hit.urls.skel, /AE_0090_50\.skel\.bytes$/u)
  // 目录名与主干前缀不一致时不登记,``Assets/Spine/X/Other.png`` 不能变成 ``X``。
  const loose = entry('Assets/Spine/X/Other.png', 'texture')
  const guarded = assetResolver({ entries: [loose] }, '/lib/', { chara: { roles: [] } }, new Map())
  assert.equal(guarded.spriteOf('X'), null)
})

test('音频解析:压缩后的 .m4a 与原始 .ogg/.wav 都能按主干名命中', () => {
  const m4a = entry('Assets/AssetBundles/Sound/Bgm/bgm40001.m4a', 'audio')
  const ogg = entry('Assets/AssetBundles/Sound/Se/se_0001.ogg', 'audio')
  const wav = entry('Assets/AssetBundles/Sound/BgVoice/plain.wav', 'audio')
  const text = entry('Assets/AssetBundles/Story/chapter_1.chapter.asset', 'text')
  const resolve = audioResolver({ entries: [m4a, ogg, wav, text] }, '/lib/')

  assert.match(resolve('bgm40001'), /bgm40001\.m4a$/u)
  assert.match(resolve('se_0001'), /se_0001\.ogg$/u)
  assert.match(resolve('plain'), /plain\.wav$/u)
  assert.equal(resolve('chapter_1.chapter'), null)
})

/**
 * 造一套立绘三件套。
 * @param {string} id - 单位号。@param {string} variant - 变体名(m0/m1)。@returns {object} 立绘 part。
 */
function portrait(id, variant) {
  const dir = `Assets/Characters/ch_${id}`
  return {
    skel: entry(`${dir}/ch_${id}_${variant}.skel.bytes`, 'skel'),
    atlas: entry(`${dir}/ch_${id}_${variant}.atlas.txt`, 'atlas'),
    textures: [entry(`${dir}/ch_${id}_${variant}.png`, 'texture')],
  }
}

/**
 * 造一个角色条目。
 * @param {string} id - 单位号。@param {string} variant - 变体名。@param {object} part - 立绘三件套。
 * @returns {object} 角色条目。
 */
function role(id, variant, part) {
  return { id, key: `${id}_${variant}`, variant, chapters: [], portrait: part, portraits: [part] }
}

test('服装后缀映射立绘变体:制服 → m0、戦闘服 → m1、其余不猜', () => {
  assert.equal(stageAssets.costumeVariant('閃-制服'), 'm0')
  assert.equal(stageAssets.costumeVariant('閃-制服L'), 'm0')
  assert.equal(stageAssets.costumeVariant('閃-戦闘服'), 'm1')
  assert.equal(stageAssets.costumeVariant('閃-戦闘服L'), 'm1')
  // 认不出的后缀与没有后缀是两种状态,都不能当成某一套变体。
  assert.equal(stageAssets.costumeVariant('閃-通常服'), null)
  assert.equal(stageAssets.costumeVariant('閃-水着'), null)
  assert.equal(stageAssets.costumeVariant('閃'), null)
  assert.equal(stageAssets.costumeVariant(''), null)
})

test('立绘选择:服装后缀决定 m0/m1,单单位角色认不出的服装按缺件处理', () => {
  const m0 = portrait('1046001', 'm0')
  const m1 = portrait('1046001', 'm1')
  const roles = [role('1046001', 'm0', m0), role('1046001', 'm1', m1)]
  const index = { entries: [m0.skel, m0.atlas, m0.textures[0], m1.skel, m1.atlas, m1.textures[0]] }
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, new Map([['1046001', '閃']]))

  assert.match(resolver.characterOf('閃-制服').urls.skel, /ch_1046001_m0\.skel\.bytes$/u)
  assert.match(resolver.characterOf('閃-制服L').urls.skel, /ch_1046001_m0\.skel\.bytes$/u)
  assert.match(resolver.characterOf('閃-戦闘服').urls.skel, /ch_1046001_m1\.skel\.bytes$/u)
  // 1046001 只有这一个单位,``通常服`` 在库里没有对应变体:不拿 m0/m1 充数。
  assert.equal(resolver.characterOf('閃-通常服'), null)
  // 没有服装后缀的台词仍按名字选中的那一套。
  assert.ok(resolver.characterOf('閃'))
})

test('立绘选择:多单位角色认不出的服装退回按名字选中的那一套', () => {
  const first = portrait('1001001', 'm1')
  const second = portrait('1001002', 'm1')
  const roles = [role('1001001', 'm1', first), role('1001002', 'm1', second)]
  const index = {
    entries: [first.skel, first.atlas, first.textures[0], second.skel, second.atlas, second.textures[0]],
  }
  const aliases = new Map([['1001001', 'ヴィーナス'], ['1001002', 'ヴィーナス']])
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, aliases)

  const hit = resolver.characterOf('ヴィーナス-水着')
  assert.ok(hit, '多单位角色认不出服装时仍应有可画的一套')
  assert.match(hit.urls.skel, /ch_1001001_m1\.skel\.bytes$/u)
})

test('单位提示:同名多单位时只取当前单位,清除后回到按名字选中的那一套', () => {
  const first = portrait('1117001', 'm1')
  const second = portrait('1117002', 'm1')
  const roles = [role('1117001', 'm1', first), role('1117002', 'm1', second)]
  const index = {
    entries: [first.skel, first.atlas, first.textures[0], second.skel, second.atlas, second.textures[0]],
  }
  const aliases = new Map([['1117001', 'ジュリエッテ'], ['1117002', 'ジュリエッテ']])
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, aliases)

  resolver.setUnitHint('1117002')
  assert.match(resolver.characterOf('ジュリエッテ-水着').urls.skel, /ch_1117002_m1\.skel\.bytes$/u)
  resolver.setUnitHint('')
  assert.match(resolver.characterOf('ジュリエッテ-水着').urls.skel, /ch_1117001_m1\.skel\.bytes$/u)
})

test('单位提示:当前单位没有立绘时不跨单位顶替', () => {
  const first = portrait('1117001', 'm1')
  const roles = [role('1117001', 'm1', first)]
  const index = { entries: [first.skel, first.atlas, first.textures[0]] }
  const aliases = new Map([['1117001', 'ジュリエッテ'], ['1117002', 'ジュリエッテ']])
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, aliases)

  resolver.setUnitHint('1117002')
  assert.equal(resolver.characterOf('ジュリエッテ-水着'), null)
})

test('名字条显示名:去掉已确认的服装后缀,不误伤带连字符的真名', () => {
  const m1 = portrait('1117002', 'm1')
  const roles = [role('1117002', 'm1', m1)]
  const index = { entries: [m1.skel, m1.atlas, m1.textures[0]] }
  const aliases = new Map([['1117002', 'エンジュ']])
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, aliases)

  assert.equal(resolver.displayNameOf('エンジュ-水着'), 'エンジュ')
  assert.equal(resolver.displayNameOf('XELOS-1'), 'XELOS-1')
  assert.equal(resolver.displayNameOf(''), '')
})

test('官方名表:按表里的单位号与变体取骨架,覆盖多单位后缀猜测', () => {
  const first = portrait('1001001', 'm1')
  const second = portrait('1001002', 'm1')
  const roles = [role('1001001', 'm1', first), role('1001002', 'm1', second)]
  const index = {
    entries: [first.skel, first.atlas, first.textures[0], second.skel, second.atlas, second.textures[0]],
  }
  const aliases = new Map([['1001001', 'フィオナ'], ['1001002', 'フィオナ']])
  const table = new Map([['フィオナ-水着', { unit: '1001002', variant: 'm1' }]])
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, aliases, table)

  const hit = resolver.characterOf('フィオナ-水着')
  assert.ok(hit)
  assert.match(hit.urls.skel, /ch_1001002_m1\.skel\.bytes$/u)
  // 表里没写的名字仍走后缀启发式。
  assert.match(resolver.characterOf('フィオナ-戦闘服').urls.skel, /ch_1001001_m1\.skel\.bytes$/u)
})

test('官方名表:没有剧情与别名的角色也能按表命中,缺件如实返回 null', () => {
  const m0 = portrait('1904001', 'm0')
  const roles = [role('1904001', 'm0', m0)]
  const index = { entries: [m0.skel, m0.atlas, m0.textures[0]] }
  const table = new Map([
    ['ニャリオン-制服', { unit: '1904001', variant: 'm0' }],
    ['ロロット-水着', { unit: '1107003', variant: 'm1' }],
  ])
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, undefined, table)

  const hit = resolver.characterOf('ニャリオン-制服')
  assert.ok(hit, '候选表里没有这个名字,官方名表要能直接命中')
  assert.match(hit.urls.skel, /ch_1904001_m0\.skel\.bytes$/u)
  // 表说用 1107003_m1,库里没有这套骨架:不拿别的单位顶替。
  assert.equal(resolver.characterOf('ロロット-水着'), null)
})

test('官方名表:prime 跳过表内名字,不再发 atlas 判类请求', async () => {
  const m1 = portrait('1001002', 'm1')
  const roles = [role('1001002', 'm1', m1)]
  const index = { entries: [m1.skel, m1.atlas, m1.textures[0]] }
  const aliases = new Map([['1001002', 'フィオナ']])
  const table = new Map([['フィオナ-水着', { unit: '1001002', variant: 'm1' }]])
  let requested = 0
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), async () => {
    requested += 1
    throw new Error('不该请求')
  }, aliases, table)

  await resolver.prime(['フィオナ-水着'])
  assert.equal(requested, 0)
})

test('官方名表:说话人小像按表里的单位取,不经过显示名候选', () => {
  /** @param {string} key @returns {object} 图鉴图标条目。 */
  const iconEntry = (key) => ({
    key,
    kind: 'icon',
    files: [{ path: key.split('/').slice(-2).join('/'), role: 'texture', bytes: 1, sha256: 'a'.repeat(64) }],
  })
  const icon = iconEntry('Assets/AssetBundles/Sprites/PictureBook/Thumb_003/chara_1904001_2_1.png')
  const table = new Map([['ニャリオン-制服', { unit: '1904001', variant: 'm0' }]])
  const resolver = assetResolver({ entries: [icon] }, '/lib/', { chara: { roles: [] } }, new Map(), undefined, undefined, table)

  assert.match(resolver.iconOf('ニャリオン-制服'), /chara_1904001_2_1\.png$/u)
  assert.equal(resolver.iconOf('名もなき群衆'), null)
})

test('说话人小像:按名字找图鉴缩略图,缺图返回 null', () => {
  /** @param {string} key @returns {object} 图鉴图标条目。 */
  const iconEntry = (key) => ({
    key,
    kind: 'icon',
    files: [{ path: key.split('/').slice(-2).join('/'), role: 'texture', bytes: 1, sha256: 'a'.repeat(64) }],
  })
  const low = iconEntry('Assets/AssetBundles/Sprites/PictureBook/Thumb_001/chara_1046001_2_1.png')
  const icon = iconEntry('Assets/AssetBundles/Sprites/PictureBook/Thumb_003/chara_1046001_2_1.png')
  const m1 = portrait('1046001', 'm1')
  const roles = [role('1046001', 'm1', m1)]
  const index = { entries: [low, icon, m1.skel, m1.atlas, m1.textures[0]] }
  const resolver = assetResolver(index, '/lib/', { chara: { roles } }, new Map(), undefined, new Map([['1046001', '閃']]))

  // Thumb_003 优先于 Thumb_001。
  assert.match(resolver.iconOf('閃-制服'), /Thumb_003\/chara_1046001_2_1\.png$/u)
  assert.equal(resolver.iconOf('名もなき群衆'), null)
  assert.equal(resolver.iconOf(''), null)
})

test('说话人小像:同名多单位时按单位提示取,清除后回到第一个单位', () => {
  /** @param {string} key @returns {object} 图鉴图标条目。 */
  const iconEntry = (key) => ({
    key,
    kind: 'icon',
    files: [{ path: key.split('/').slice(-2).join('/'), role: 'texture', bytes: 1, sha256: 'a'.repeat(64) }],
  })
  const first = iconEntry('Assets/AssetBundles/Sprites/Chara/Thumb_001/chara_1117001_2_1.png')
  const second = iconEntry('Assets/AssetBundles/Sprites/Chara/Thumb_001/chara_1117002_2_1.png')
  const roles = [role('1117001', 'm1', null), role('1117002', 'm1', null)]
  const aliases = new Map([['1117001', 'ジュリエッテ'], ['1117002', 'ジュリエッテ']])
  const resolver = assetResolver({ entries: [first, second] }, '/lib/', { chara: { roles } }, new Map(), undefined, aliases)

  assert.match(resolver.iconOf('ジュリエッテ-水着'), /chara_1117001_2_1\.png$/u)
  resolver.setUnitHint('1117002')
  assert.match(resolver.iconOf('ジュリエッテ-水着'), /chara_1117002_2_1\.png$/u)
})

/** @returns {object} 带特效文档与两张贴图的预制体条目。 */
function effectEntry() {
  return {
    key: 'Assets/AssetBundles/Adventure/Effects/AE_0010.prefab',
    kind: 'ui',
    files: [
      { path: 'assets/ui/deadbeef/AE_0010.json', role: 'effect', bytes: 10, sha256: 'a'.repeat(64) },
      { path: 'assets/ui/deadbeef/image-abc.png', role: 'image', bytes: 20, sha256: 'b'.repeat(64) },
      { path: 'assets/ui/deadbeef/image-def.png', role: 'image', bytes: 30, sha256: 'c'.repeat(64) },
    ],
  }
}

test('特效解析:AE_* 预制体条目按素材名命中,贴图按落盘名索引', () => {
  const resolver = assetResolver({ entries: [effectEntry()] }, '/lib/', { chara: { roles: [] } }, new Map())

  // 同一份条目也能被骨架解析看到,但它没有骨架三件套,所以 spriteOf 必须返回 null,
  // 播放层才会回退到特效。
  assert.equal(resolver.spriteOf('AE_0010'), null)
  const hit = resolver.effectOf('AE_0010')
  assert.equal(hit.kind, 'effect')
  assert.match(hit.images.get('image-abc.png'), /\/lib\/assets\/ui\/deadbeef\/image-abc\.png$/u)
  assert.match(hit.images.get('image-def.png'), /image-def\.png$/u)
  assert.equal(resolver.effectOf('AE_9999'), null)
})

test('特效解析:load 取回文档并校验,HTTP 失败与非法文档都拒绝', async () => {
  const urls = []
  const ok = async (url) => {
    urls.push(url)
    return {
      ok: true,
      json: async () => ({
        schema: 1,
        format: 'tskx-effect',
        version: 1,
        pixelsPerUnit: 100,
        playable: false,
        layers: [],
      }),
    }
  }
  const resolver = assetResolver({ entries: [effectEntry()] }, '/lib/', { chara: { roles: [] } }, new Map(), ok)
  const hit = resolver.effectOf('AE_0010')
  const doc = await hit.load()
  assert.equal(doc.pixelsPerUnit, 100)
  assert.match(urls[0], /AE_0010\.json$/u)

  const broken = assetResolver(
    { entries: [effectEntry()] },
    '/lib/',
    { chara: { roles: [] } },
    new Map(),
    async () => ({ ok: false, status: 404, json: async () => ({}) }),
  )
  await assert.rejects(broken.effectOf('AE_0010').load(), /404/u)

  const mismatched = assetResolver(
    { entries: [effectEntry()] },
    '/lib/',
    { chara: { roles: [] } },
    new Map(),
    async () => ({ ok: true, json: async () => ({ schema: 1, format: 'dotabyss-effect', version: 1, pixelsPerUnit: 1, layers: [] }) }),
  )
  await assert.rejects(mismatched.effectOf('AE_0010').load(), /format/u)
})

test('特效解析:AE_* 预制体条目里的粒子文档与贴图按短名命中', async () => {
  const effectKey = 'Assets/AssetBundles/Adventure/Effects/AE_0010.prefab'
  const effectEntry = {
    key: effectKey,
    kind: 'ui',
    files: [
      { path: 'assets/ui/abcd1234/AE_0010.json', role: 'effect', bytes: 10, sha256: 'a'.repeat(64) },
      { path: 'assets/ui/abcd1234/image-abc.png', role: 'image', bytes: 20, sha256: 'b'.repeat(64) },
      { path: 'assets/ui/abcd1234/image-def.png', role: 'image', bytes: 30, sha256: 'c'.repeat(64) },
    ],
  }
  const document = {
    schema: 1,
    format: 'tskx-effect',
    version: 1,
    pixelsPerUnit: 100,
    playable: true,
    layers: [{
      name: 'smoke', file: 'image-abc.png', position: [0, 0, 0], scale: [1, 1, 1],
      localScale: [1, 1, 1], scalingMode: 1, lengthInSec: 1, looping: true,
      startDelay: {}, blend: 'alpha', renderMode: 0,
      initial: {}, emission: {}, shape: {}, velocity: {}, size: {}, color: {}, rotation: {},
    }],
  }
  const seen = []
  const resolver = assetResolver(
    { entries: [effectEntry] },
    '/lib/',
    { chara: { roles: [] } },
    new Map(),
    async (url) => {
      seen.push(url)
      return { ok: true, json: async () => document }
    },
  )

  // 特效条目不产骨架:先试 spriteOf 会得到 null,播放层才回退到 effectOf。
  assert.equal(resolver.spriteOf('AE_0010'), null)
  const hit = resolver.effectOf('AE_0010')
  assert.equal(hit.kind, 'effect')
  assert.match(hit.images.get('image-abc.png'), /\/lib\/assets\/ui\/abcd1234\/image-abc\.png$/u)
  assert.match(hit.images.get('image-def.png'), /image-def\.png$/u)
  const parsed = await hit.load()
  assert.equal(parsed.layers.length, 1)
  assert.match(seen[0], /\/lib\/assets\/ui\/abcd1234\/AE_0010\.json$/u)
  assert.equal(resolver.effectOf('AE_9999'), null)
})

test('特效解析:文档取不回来时 load 抛出,不产出空特效', async () => {
  const effectEntry = {
    key: 'Assets/AssetBundles/Adventure/Effects/AE_0061.prefab',
    files: [{ path: 'assets/ui/ef/AE_0061.json', role: 'effect', bytes: 10, sha256: 'a'.repeat(64) }],
  }
  const resolver = assetResolver(
    { entries: [effectEntry] },
    '/lib/',
    { chara: { roles: [] } },
    new Map(),
    async () => ({ ok: false, status: 404 }),
  )

  const hit = resolver.effectOf('AE_0061')
  await assert.rejects(hit.load(), /404/u)
})
