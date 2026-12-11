import assert from 'node:assert/strict'
import test from 'node:test'
import * as downloadApi from '../../viewer/app/core/downloads.js'
import {
  batchPayloads, buildDownloadPayload, cancelTask, chapterStoryPayload,
  charaStoryPayload, isGenerationConflictError,
  listTasks, normalizeBatchPick, spritePayload, startTask, voicePayload,
  chapterAssetCoverage,
} from '../../viewer/app/core/downloads.js'

test('payload 组装:缺范围或缺游戏 id 拒绝,公共缺省 0 上限 + HighQuality', () => {
  assert.throws(() => buildDownloadPayload({ game: 'tskx' }), /范围为空/)
  assert.throws(() => buildDownloadPayload({ groups: ['g1'] }), /游戏 id/)
  const ok = buildDownloadPayload({ game: 'tskx', kinds: ['story'], groups: ['1001001'] })
  assert.equal(ok.limit, 0)
  assert.equal(ok.quality, 'HighQuality')
  assert.deepEqual(ok.groups, ['1001001'])
})

test('角色三类素材的映射:立绘 ch/sd/st + all 层,语音双前缀,剧情 = 整章组', () => {
  assert.deepEqual(spritePayload('tskx', 1001001), {
    game: 'tskx', kinds: ['chara'], groups: ['ch_1001001', 'sd_1001001', 'st_1001001'],
    layer: 'all', limit: 0, quality: 'HighQuality',
  })
  assert.deepEqual(voicePayload('tskx', '1001001'), {
    game: 'tskx', kinds: ['voice'], limit: 0, quality: 'HighQuality',
    prefixes: ['Assets/AssetBundles/Sound/Voice/1001001/',
      'Assets/AssetBundles/Sound/Voice/ImportChara/1001001/'],
  })
  assert.deepEqual(charaStoryPayload('tskx', '1001001'), {
    game: 'tskx', kinds: ['story'], groups: ['1001001'], limit: 0, quality: 'HighQuality',
  })
  const withAssets = charaStoryPayload('tskx', '1001001', { bg: ['bg_adv_006_1'], cutin: ['1001001'] })
  assert.deepEqual(withAssets.groups, ['1001001', 'bg_adv_006_1', '1001001'])
})

test('单章剧情映射:无素材退化为章节包,带素材则连同 bg/bgm/se/ui/静帧与立绘组', () => {
  assert.deepEqual(chapterStoryPayload('tskx', 'MainScenario0001'), {
    game: 'tskx', kinds: ['story'], groups: ['MainScenario0001'], limit: 0, quality: 'HighQuality',
  })
  const payload = chapterStoryPayload('tskx', '1001001', {
    bg: ['bg_adv_006_1', 'EM_001', 'BE_001', 'bad name'], bgm: ['BGM_A013'],
    se: ['SE_0011'], ui: ['AE_0030'], cutin: ['1001001'],
    still: ['st_1001001', 'still_031'], chara: ['ch_1001001'],
  })
  assert.deepEqual(payload.kinds, [
    'story', 'bg', 'bgm', 'se', 'ui', 'cutin', 'chara', 'voice', 'picturebook',
  ])
  assert.deepEqual(payload.groups, [
    '1001001', 'bg_adv_006_1', 'EM_001', 'BE_001', 'BGM_A013', 'SE_0011', 'AE_0030',
    '1001001', 'st_1001001', 'still_031', 'ch_1001001',
  ])
  assert.throws(() => chapterStoryPayload('tskx', '../etc'), /不合法/)
  assert.throws(() => chapterStoryPayload('tskx', ''), /不合法/)
})

test('单章剧情映射:剧情语音与背景语音随章节下载', () => {
  const payload = chapterStoryPayload('tskx', '1048004', {
    cutin: ['1048004'], still: ['st_1048004'],
    voice: ['a0484_042_000350', 'a0484_042_000351'],
    bgvoice: ['b0484_042_000080'],
  })
  assert.deepEqual(payload.kinds, ['story', 'bg', 'bgm', 'se', 'ui', 'cutin', 'chara', 'voice', 'picturebook'])
  assert.deepEqual(payload.groups, [
    '1048004', '1048004', 'st_1048004',
    'a0484_042_000350', 'a0484_042_000351', 'b0484_042_000080',
  ])
})

test('章节批量映射:按章去重并合并去重后的场景组,保留跨版本选项', () => {
  assert.equal(typeof downloadApi.chaptersStoryPayload, 'function')

  const payload = downloadApi.chaptersStoryPayload('tskx', [
    { asset: 'MainScenario0001', assets: { bg: ['bg_001', 'bg_shared'], se: ['SE_001'] } },
    { id: 'MainScenario0002', assets: { bg: ['bg_shared', 'bg_002'], ui: ['AE_001'] } },
    { asset: 'MainScenario0001', assets: { bg: ['bg_003'], se: ['bg_002'] } },
    { asset: 'MainScenario0003', assets: { voice: ['a001_002_0001'], bgvoice: ['b001_002_0002'] } },
  ], { allowVersionChange: true })

  assert.deepEqual(payload, {
    game: 'tskx', kinds: ['story', 'bg', 'bgm', 'se', 'ui', 'cutin', 'chara', 'voice', 'picturebook'],
    groups: ['MainScenario0001', 'MainScenario0002', 'MainScenario0003', 'bg_001', 'bg_shared',
      'bg_002', 'bg_003', 'SE_001', 'AE_001', 'a001_002_0001', 'b001_002_0002'],
    limit: 0, quality: 'HighQuality', allow_version_change: true,
  })
  assert.deepEqual(downloadApi.chaptersStoryPayload('tskx', [{ id: 'MainScenario0003' }]), {
    game: 'tskx', kinds: ['story'], groups: ['MainScenario0003'], limit: 0, quality: 'HighQuality',
  })
  assert.throws(() => downloadApi.chaptersStoryPayload('tskx', []), /不能为空/u)
  assert.throws(() => downloadApi.chaptersStoryPayload('tskx', [null]), /章节项不合法/u)
  assert.throws(() => downloadApi.chaptersStoryPayload('tskx', [{}]), /章节资源名不合法/u)
  assert.throws(() => downloadApi.chaptersStoryPayload('tskx', [{ asset: '../bad' }]), /章节资源名不合法/u)
})

test('TSKX 角色动画映射:只请求 HighQuality 下的 bc/ex 与 tf 单位前缀并取 general/adult', () => {
  assert.equal(typeof downloadApi.animationPayload, 'function')

  assert.deepEqual(downloadApi.animationPayload('tskx', '1001001'), {
    game: 'tskx', kinds: ['cutin', 'anim'],
    prefixes: [
      'Assets/AssetBundles/Cutin/Characters/HighQuality/general/1001001/bc_1001001',
      'Assets/AssetBundles/Cutin/Characters/HighQuality/general/1001001/ex_1001001',
      'Assets/AssetBundles/Cutin/Characters/HighQuality/adult/1001001/bc_1001001',
      'Assets/AssetBundles/Cutin/Characters/HighQuality/adult/1001001/ex_1001001',
      'Assets/AssetBundles/GachaCharaAnim/HighQuality/general/tf_1001001/',
      'Assets/AssetBundles/GachaCharaAnim/HighQuality/adult/tf_1001001/',
    ],
    layer: 'all', limit: 0, quality: 'HighQuality',
  })
  assert.throws(() => downloadApi.animationPayload('tskx', ''), /单位 id 不合法/u)
  assert.throws(() => downloadApi.animationPayload('tskx', '../1001001'), /单位 id 不合法/u)
  assert.throws(() => downloadApi.animationPayload('tskx', '10010010'), /单位 id 不合法/u)
  assert.equal(downloadApi.animationPayload('tskx', 1001001, { allowVersionChange: true }).allow_version_change, true)
})

test('批量聚合:剧情连带立绘,三类各至多一个任务,顺序为立绘 → 语音 → 剧情,未勾不产生任务', () => {
  const payloads = batchPayloads('tskx', [
    { id: '1001001', voice: true, sprites: true, story: true },
    { id: '1001002', voice: true, sprites: false, story: true },
  ])
  assert.equal(payloads.length, 3)
  assert.deepEqual(payloads[0].groups, [
    'ch_1001001', 'sd_1001001', 'st_1001001',
  ])
  assert.deepEqual(payloads[1].prefixes, [
    'Assets/AssetBundles/Sound/Voice/1001001/', 'Assets/AssetBundles/Sound/Voice/ImportChara/1001001/',
    'Assets/AssetBundles/Sound/Voice/1001002/', 'Assets/AssetBundles/Sound/Voice/ImportChara/1001002/',
  ])
  assert.deepEqual(payloads[2].kinds, ['story'])
  assert.deepEqual(batchPayloads('tskx', []), [])
  assert.deepEqual(batchPayloads('tskx', [{ id: '1001001', voice: false, sprites: false, story: false }]), [])
})

test('批量聚合:立绘与剧情同选时不重复组,仅 R18 与剧情共用同一个章包', () => {
  const both = batchPayloads('tskx', [{ id: '1001001', sprites: true, story: true }])
  assert.equal(both.length, 2)
  assert.deepEqual(both[0].groups, ['ch_1001001', 'sd_1001001', 'st_1001001'])
  assert.deepEqual(both[1].groups, ['1001001'])

  const r18 = batchPayloads('tskx', [{ id: '1001002', r18: true }])
  assert.equal(r18.length, 2)
  assert.deepEqual(r18[0].groups, ['ch_1001002', 'sd_1001002', 'st_1001002'])
  assert.deepEqual(r18[1].kinds, ['story'])
  assert.deepEqual(r18[1].groups, ['1001002'])

  const mixed = batchPayloads('tskx', [
    { id: '1001001', sprites: true, story: true, r18: true },
    { id: '1001002', sprites: true },
  ])
  assert.deepEqual(mixed[0].groups, [
    'ch_1001001', 'sd_1001001', 'st_1001001',
    'ch_1001002', 'sd_1001002', 'st_1001002',
  ])
})

test('批量仅 R18:章节包保留,场景组沿用整章素材', () => {
  const payloads = batchPayloads('tskx', [{
    id: '1001001',
    r18: true,
    assets: { bg: ['bg_normal'], se: ['SE_NORMAL'], ui: ['AE_NORMAL'] },
  }])

  assert.equal(payloads.length, 2)
  assert.deepEqual(payloads[0].groups, ['ch_1001001', 'sd_1001001', 'st_1001001'])
  assert.deepEqual(payloads[1], {
    game: 'tskx', kinds: ['story', 'bg', 'bgm', 'se', 'ui', 'cutin', 'chara', 'voice', 'picturebook'],
    groups: ['1001001', 'bg_normal', 'SE_NORMAL', 'AE_NORMAL'],
    limit: 0, quality: 'HighQuality',
  })

  const allStory = batchPayloads('tskx', [{
    id: '1001001', story: true, r18: true,
    assets: { bg: ['bg_normal', 'bg_r18'] },
    r18Assets: { bg: ['bg_r18'] },
  }])
  assert.deepEqual(allStory[1].groups, ['1001001', 'bg_normal', 'bg_r18'])

  const withVoice = batchPayloads('tskx', [{
    id: '1048004', story: true,
    assets: {
      cutin: ['1048004'], still: ['st_1048004'],
      voice: ['a0484_042_000350'], bgvoice: ['b0484_042_000080'],
    },
  }])
  assert.deepEqual(withVoice[1].kinds, ['story', 'bg', 'bgm', 'se', 'ui', 'cutin', 'chara', 'voice', 'picturebook'])
  assert.deepEqual(withVoice[1].groups, [
    '1048004', '1048004', 'st_1048004', 'a0484_042_000350', 'b0484_042_000080',
  ])
})

test('单集场景素材:从当前集起点截取背景、音效、演出组与语音,保留章节共用组', () => {
  const collect = downloadApi.episodeAssetGroups
  assert.equal(typeof collect, 'function')

  const program = { instructions: [
    { op: 'label', args: ['episode-1'] },
    { op: 'bg', args: ['bg_normal'] },
    { op: 'se', args: ['SE_NORMAL'] },
    { op: 'sprite', args: ['AE_NORMAL'] },
    { op: 'endscenario', args: [] },
    { op: 'label', args: ['episode-r18'] },
    { op: 'bg', args: ['bg_r18'] },
    { op: 'sprite', args: ['EM_R18'] },
    { op: 'sprite', args: ['BE_001'] },
    { op: 'sprite', args: ['STILL_031'] },
    { op: 'sprite', args: ['ch_1001001_b'] },
    { op: 'bgevent', args: ['st_1001001'] },
    { op: 'bgm', args: ['BGM_A013'] },
    { op: 'se', args: ['SE_R18'] },
    { op: 'bgse', args: ['SE_3258'] },
    { op: 'sprite', args: ['AE_R18'] },
    { op: 'text', args: ['R18 scene', '', 'a001_002_0001'] },
    { op: 'bgvoice', args: ['b0484_042_000080'] },
    { op: 'bgvoice', args: ['bg_rain'] },
  ] }
  const episodes = [
    { label: 'episode-1', scenarioNo: 'S1', title: '普通话' },
    { label: 'episode-r18', scenarioNo: 'S2', title: 'R18', r18: true },
  ]

  assert.deepEqual(collect(program, episodes, [1], {
    cutin: ['cutin_shared', 'cutin_shared'], still: ['still_shared'],
  }), {
    bg: ['BE_001', 'EM_R18', 'bg_r18', 'bg_rain'], bgm: ['BGM_A013'],
    se: ['SE_3258', 'SE_R18'], ui: ['AE_R18'], still: ['still_031', 'still_shared'],
    chara: ['ch_1001001', 'st_1001001'], voice: ['a001_002_0001'],
    bgvoice: ['b0484_042_000080'], cutin: ['cutin_shared'],
  })
  assert.throws(() => collect(null, episodes, [1]), /剧本程序不可用/u)
  assert.throws(() => collect(program, [], [0]), /集列表为空/u)
  assert.throws(() => collect(program, episodes, [8]), /没有选中/u)
})

test('单集场景素材:演出特效实例名归一成骨架组', () => {
  const program = { instructions: [
    { op: 'label', args: ['episode-1'] },
    { op: 'sprite', args: ['AE_0181_1', '', 'EffectF', '-555', '173', '', '', 'AE_0181', '', 'Keep'] },
    { op: 'sprite', args: ['AE_0181_2', '', 'EffectF', '-431', '173', '', '', 'AE_0181', '', 'Keep'] },
    { op: 'sprite', args: ['AE_0141', '', 'Wipe', '0', '0', '', '', 'AE_0141', '', 'Delete'] },
    { op: 'se', args: ['SE_2006'] },
  ] }
  const groups = downloadApi.episodeAssetGroups(program, [{ label: 'episode-1' }], [0], {})
  assert.deepEqual(groups.ui, ['AE_0141', 'AE_0181'], '实例名去重后只剩基组')
  assert.deepEqual(groups.se, ['SE_2006'])
})

test('批量动画保持分类独立且去重;未选动画时旧 payload 输出不变', () => {
  assert.deepEqual(batchPayloads('tskx', [{ id: '1001001', sprites: true }]), [{
    game: 'tskx', kinds: ['chara'], groups: ['ch_1001001', 'sd_1001001', 'st_1001001'],
    layer: 'all', limit: 0, quality: 'HighQuality',
  }])

  const payloads = batchPayloads('tskx', [
    { id: '1001001', voice: true, sprites: true, story: true, animation: true },
    { id: '1001002', animation: true },
    { id: '1001001', animation: true },
  ], { allowVersionChange: true })
  assert.deepEqual(payloads.map((payload) => payload.kinds), [
    ['chara'], ['voice'], ['story'], ['cutin', 'anim'],
  ])
  assert.deepEqual(payloads[3].prefixes, [
    'Assets/AssetBundles/Cutin/Characters/HighQuality/general/1001001/bc_1001001',
    'Assets/AssetBundles/Cutin/Characters/HighQuality/general/1001001/ex_1001001',
    'Assets/AssetBundles/Cutin/Characters/HighQuality/adult/1001001/bc_1001001',
    'Assets/AssetBundles/Cutin/Characters/HighQuality/adult/1001001/ex_1001001',
    'Assets/AssetBundles/GachaCharaAnim/HighQuality/general/tf_1001001/',
    'Assets/AssetBundles/GachaCharaAnim/HighQuality/adult/tf_1001001/',
    'Assets/AssetBundles/Cutin/Characters/HighQuality/general/1001002/bc_1001002',
    'Assets/AssetBundles/Cutin/Characters/HighQuality/general/1001002/ex_1001002',
    'Assets/AssetBundles/Cutin/Characters/HighQuality/adult/1001002/bc_1001002',
    'Assets/AssetBundles/Cutin/Characters/HighQuality/adult/1001002/ex_1001002',
    'Assets/AssetBundles/GachaCharaAnim/HighQuality/general/tf_1001002/',
    'Assets/AssetBundles/GachaCharaAnim/HighQuality/adult/tf_1001002/',
  ])
  for (const payload of payloads) assert.equal(payload.allow_version_change, true)
})

test('批量勾选归一化:全部剧情与仅 R18 互斥,两者都连带立绘', () => {
  assert.deepEqual(normalizeBatchPick({ story: true }), {
    voice: false, sprites: true, story: true, r18: false, animation: false,
  })
  assert.deepEqual(normalizeBatchPick({ r18: true }, true), {
    voice: false, sprites: true, story: false, r18: true, animation: false,
  })
  assert.deepEqual(normalizeBatchPick({ story: true, sprites: false }), {
    voice: false, sprites: false, story: true, r18: false, animation: false,
  }, '页面可跳过已下载立绘,剧情任务仍可提交')
  assert.deepEqual(normalizeBatchPick({ r18: true, sprites: false }, true), {
    voice: false, sprites: false, story: false, r18: true, animation: false,
  }, '仅 R18 选择同样可跳过已下载立绘')
  assert.deepEqual(normalizeBatchPick({ r18: true }, false), {
    voice: false, sprites: false, story: false, r18: false, animation: false,
  })
  assert.deepEqual(normalizeBatchPick({ voice: true }), {
    voice: true, sprites: false, story: false, r18: false, animation: false,
  })
  assert.deepEqual(normalizeBatchPick({ animation: true }), {
    voice: false, sprites: false, story: false, r18: false, animation: true,
  })
  assert.deepEqual(normalizeBatchPick({ voice: true, sprites: true, story: true, r18: true }, true), {
    voice: true, sprites: true, story: true, r18: false, animation: false,
  })
  assert.deepEqual(normalizeBatchPick(), {
    voice: false, sprites: false, story: false, r18: false, animation: false,
  })
})

test('批量剧情合并各角色的章节素材组,无素材时退化为纯章节包', () => {
  const payloads = batchPayloads('tskx', [
    { id: '1001001', story: true, assets: { bg: ['bg_adv_006_1'], se: ['SE_0011'], cutin: ['1001001'], still: ['st_1001001'] } },
    { id: '1001002', story: true, assets: { bg: ['bg_adv_006_1', 'bg_adv_007_2'], ui: ['AE_0030'] } },
  ])
  assert.equal(payloads.length, 2)
  assert.deepEqual(payloads[0].groups, [
    'ch_1001001', 'sd_1001001', 'st_1001001',
    'ch_1001002', 'sd_1001002', 'st_1001002',
  ])
  assert.deepEqual(payloads[1].kinds, ['story', 'bg', 'bgm', 'se', 'ui', 'cutin', 'chara', 'voice', 'picturebook'])
  assert.deepEqual(payloads[1].groups, [
    '1001001', '1001002', 'bg_adv_006_1', 'bg_adv_007_2', 'SE_0011', 'AE_0030', '1001001', 'st_1001001',
  ])
  const plain = batchPayloads('tskx', [{ id: '1001001', story: true }])
  assert.deepEqual(plain[0].groups, ['ch_1001001', 'sd_1001001', 'st_1001001'])
  assert.deepEqual(plain[1].kinds, ['story'])
  assert.deepEqual(plain[1].groups, ['1001001'])
})

test('任务 API:listTasks 校验形状,startTask 202 取 id 且 4xx 带详情,cancelTask 返回受理结果', async () => {
  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push([url, options])
    if (url === '/api/tasks' && (!options || options.method !== 'POST')) {
      return { ok: true, status: 200, json: async () => ({ tasks: [{ id: 't1' }] }) }
    }
    if (url === '/api/tasks' && options.method === 'POST') {
      if (options.body.includes('bad')) {
        return { ok: false, status: 400, text: async () => JSON.stringify({ detail: '范围不合法' }) }
      }
      return { ok: true, status: 202, json: async () => ({ id: 'task-9' }) }
    }
    if (String(url).endsWith('/cancel')) return { ok: true, status: 200, json: async () => ({ cancelled: true }) }
    throw new Error('unexpected ' + url)
  }
  assert.deepEqual(await listTasks({ fetchImpl }), [{ id: 't1' }])
  assert.equal(await startTask({ game: 'tskx', groups: ['g'] }, { fetchImpl }), 'task-9')
  await assert.rejects(startTask({ game: 'tskx', groups: ['bad'] }, { fetchImpl }), /HTTP 400 范围不合法/)
  assert.equal(await cancelTask('task-9', { fetchImpl }), true)
  assert.equal(calls[1][1].method, 'POST')
  assert.equal(calls[1][1].headers['Content-Type'], 'application/json')
})

test('任务 API:纯文本错误正文进入提示,HTTP 409 重复任务可被页面识别', async () => {
  const body = '409 这组资源已经在下载任务里了,不用重复创建;已有任务 abc123'
  const fetchImpl = async () => ({ ok: false, status: 409, text: async () => body })
  await assert.rejects(
    startTask({ game: 'dotabyss', groups: ['g'] }, { fetchImpl }),
    /HTTP 409\b[\s\S]*已有任务 abc123/u,
  )

  const longBody = 'x'.repeat(2000)
  const longFetch = async () => ({ ok: false, status: 409, text: async () => longBody })
  await assert.rejects(startTask({ game: 'dotabyss', groups: ['g'] }, { fetchImpl: longFetch }), (error) => {
    assert.equal(error.message, '起任务失败(HTTP 409 ' + longBody.slice(0, 200) + ')')
    return true
  })

  const brokenFetch = async () => ({ ok: false, status: 409, text: async () => { throw new Error('stream') } })
  await assert.rejects(startTask({ game: 'dotabyss', groups: ['g'] }, { fetchImpl: brokenFetch }), (error) => {
    assert.equal(error.message, '起任务失败(HTTP 409)')
    return true
  })
})

test('任务 API:JSON 错误正文仍取 detail', async () => {
  const fetchImpl = async () => ({
    ok: false, status: 409, text: async () => JSON.stringify({ detail: '已有任务 json-1' }),
  })
  await assert.rejects(
    startTask({ game: 'dotabyss', groups: ['g'] }, { fetchImpl }),
    /HTTP 409 已有任务 json-1/u,
  )
})

test('任务 API:坏形状响应显式失败', async () => {
  const bad = async (url) => ({ ok: true, status: 200, json: async () => ({ nope: 1 }) })
  await assert.rejects(listTasks({ fetchImpl: bad }), /不合法/)
  const noId = { ok: true, status: 202, json: async () => ({}) }
  await assert.rejects(startTask({ game: 'tskx', groups: ['g'] }, { fetchImpl: async () => noId }), /缺少 id/)
  const fail = { ok: false, status: 500, json: async () => ({}) }
  await assert.rejects(cancelTask('t', { fetchImpl: async () => fail }), /HTTP 500/)
})

test('代际撞号识别:FileExistsError + 代际说明才算,其他失败与空值不算', () => {
  const real = "FileExistsError: 版本化索引已存在且内容不同，禁止覆盖不可变索引: E:\\lib\\tskx\\index\\g0052.json"
  assert.equal(isGenerationConflictError(real), true)
  assert.equal(isGenerationConflictError("FileExistsError: 别的文件已存在"), false)
  assert.equal(isGenerationConflictError("导出失败:代际损坏"), false)
  assert.equal(isGenerationConflictError(""), false)
  assert.equal(isGenerationConflictError(null), false)
  assert.equal(isGenerationConflictError(undefined), false)
  assert.equal(isGenerationConflictError({ message: real }), false)
})

test('章节素材覆盖:bg/se/ui/cutin/still 各组对着组集合计数', () => {
  const groups = new Set(['bg_adv_006_1', 'SE_0011', 'AE_0030', '1001001', 'st_1001001'])
  const assets = {
    bg: ['bg_adv_006_1', 'EM_001', 'bg_adv_007_2'],
    se: ['SE_0011', 'SE_0015'],
    ui: ['AE_0030'],
    cutin: ['1001001'],
    still: ['st_1001001'],
  }
  assert.deepEqual(chapterAssetCoverage(assets, groups), { total: 8, have: 5 })
  // 没有素材数据 / 空对象
  assert.deepEqual(chapterAssetCoverage({}, groups), { total: 0, have: 0 })
  assert.deepEqual(chapterAssetCoverage(null, groups), { total: 0, have: 0 })
  // 组集合缺失时仍给出引用总数
  assert.deepEqual(chapterAssetCoverage(assets, null), { total: 8, have: 0 })
})

test('跨版本开关:默认不下发,显式 true/false 原样映射,scope 夹带被丢弃', () => {
  const plain = buildDownloadPayload({ game: 'tskx', groups: ['g1'] })
  assert.equal(Object.hasOwn(plain, 'allow_version_change'), false)

  const on = buildDownloadPayload({ game: 'tskx', groups: ['g1'] }, { allowVersionChange: true })
  assert.equal(on.allow_version_change, true)
  const off = buildDownloadPayload({ game: 'tskx', groups: ['g1'] }, { allowVersionChange: false })
  assert.equal(off.allow_version_change, false)

  const sneaked = buildDownloadPayload({
    game: 'tskx', groups: ['g1'], allow_version_change: true,
  })
  assert.equal(Object.hasOwn(sneaked, 'allow_version_change'), false)
})

test('跨版本开关:非布尔值显式抛错', () => {
  for (const bad of ['yes', 'true', 1, 0, null, {}, []]) {
    assert.throws(
      () => buildDownloadPayload({ game: 'tskx', groups: ['g1'] }, { allowVersionChange: bad }),
      /allowVersionChange 必须是布尔值/u,
    )
  }
  assert.throws(() => spritePayload('tskx', 1001001, { allowVersionChange: 'yes' }), /布尔/u)
  assert.throws(() => batchPayloads('tskx', [], { allowVersionChange: 1 }), /布尔/u)
})

test('跨版本开关:四类单项与批量任务都透传 true', () => {
  const options = { allowVersionChange: true }
  assert.equal(spritePayload('tskx', 1001001, options).allow_version_change, true)
  assert.equal(voicePayload('tskx', 1001001, options).allow_version_change, true)
  assert.equal(chapterStoryPayload('tskx', 'MainScenario0001', undefined, options).allow_version_change, true)
  assert.equal(
    charaStoryPayload('tskx', '1001001', { bg: ['bg_adv_006_1'] }, options).allow_version_change,
    true,
  )
  const payloads = batchPayloads('tskx', [
    { id: '1001001', sprites: true, voice: true, story: true },
    { id: '1001002', sprites: false, voice: true, story: false },
  ], options)
  assert.equal(payloads.length, 3)
  for (const payload of payloads) {
    assert.equal(payload.allow_version_change, true)
  }
  // 批量默认不下发,也不影响原有字段
  const plain = batchPayloads('tskx', [{ id: '1001001', sprites: true }])
  assert.equal(Object.hasOwn(plain[0], 'allow_version_change'), false)
  assert.deepEqual(plain[0].groups, ['ch_1001001', 'sd_1001001', 'st_1001001'])
})
