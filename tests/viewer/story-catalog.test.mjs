import assert from 'node:assert/strict'
import test from 'node:test'
import { buildCatalog, chapterOf, findChapter, findRole } from '../../viewer/app/core/story-catalog.js'
import { storyText } from '../../viewer/app/core/story.js'

/** @param {string} key - 资源键。@param {string} kind - 条目种类。@param {string[]} [roles] - 文件角色。 @returns {object} 索引条目。 */
function entry(key, kind, roles = ['text']) {
  return {
    key, kind, group: key.split('/').pop(),
    tags: [], ext: {},
    files: roles.map((role) => ({ path: key, role, bytes: 1, sha256: 'x' })),
  }
}

/**
 * 造一套 Spine 三件套(骨架 / atlas / 贴图),路径按真实目录形状拼。
 * @param {string} dir - 目录,如 ``Characters/HighQuality/general/ch_1001001``。@param {string} stem - 主干名。
 * @returns {object[]} 三个条目。
 */
function spine(dir, stem) {
  const base = `Assets/AssetBundles/${dir}/${stem}`
  return [
    entry(`${base}.skel.bytes`, 'chara', ['skel']),
    entry(`${base}.atlas.txt`, 'chara', ['atlas']),
    entry(`${base}.png`, 'chara', ['texture']),
  ]
}

test('章节号:取文件名主干,不按数字正则抠', () => {
  assert.equal(chapterOf('Assets/Adventure/MainScenario/MainScenario0000.chapter.asset'), 'MainScenario0000')
  assert.equal(chapterOf('Assets/Adventure/ImportChara/1002002.chapter.asset'), '1002002')
  assert.equal(chapterOf('Assets/Adventure/ImportChara/1002002.book.asset'), '')
  assert.equal(chapterOf(undefined), '')
})

test('目录:按资源目录归三部分,活动再按子类分组', () => {
  const index = {
    entries: [
      entry('Assets/Adventure/MainScenario/MainScenario0002.chapter.asset', 'story'),
      entry('Assets/Adventure/MainScenario/MainScenario0001.chapter.asset', 'story'),
      entry('Assets/Adventure/StoryEventScenario/StoryEventScenario0007.chapter.asset', 'story'),
      entry('Assets/Adventure/SubjugationEventScenario/SubjugationEventScenario0003.chapter.asset', 'story'),
      entry('Assets/Adventure/ImportChara/1002002.chapter.asset', 'story'),
      entry('Assets/Adventure/Chapters/Master/Master.book.asset', 'story'),
    ],
  }
  const catalog = buildCatalog(index)
  const [main, event, chara] = catalog.areas
  assert.equal(main.label, '主线剧情')
  assert.deepEqual(main.groups[0].items.map((item) => item.id), ['MainScenario0001', 'MainScenario0002'])
  assert.equal(event.groups.length, 2)
  assert.deepEqual(event.groups.map((group) => group.label), ['剧情活动', '讨伐活动'])
  assert.equal(chara.id, 'chara')
  // 角色页五个栏目:剧情 / 立绘 / 语音 / 插画 / 动画。
  assert.deepEqual(catalog.chara.sections.map((section) => section.id), ['story', 'portrait', 'voice', 'picture', 'movie'])
  assert.deepEqual(catalog.chara.roles.map((role) => role.key), ['1002002'])
  assert.deepEqual(catalog.chara.roles[0].chapters.map((item) => item.id), ['1002002'])
  // Master.book 不是章节,不能被算进目录。
  assert.equal(catalog.chapterCount, 5)
})

test('目录:编译过的章节标记为可播,没编译的照样列出但不可播', () => {
  const index = {
    entries: [
      entry('Assets/Adventure/ImportChara/1002002.chapter.asset', 'story'),
      entry('Assets/Adventure/ImportChara/1003001.chapter.asset', 'story'),
      { ...entry('story/1002002.json', 'other'), tags: ['story-program'], ext: { chapter: '1002002' } },
    ],
  }
  const catalog = buildCatalog(index)
  assert.equal(findChapter(catalog, '1002002').item.playable, true)
  assert.equal(findChapter(catalog, '1003001').item.playable, false)
})

test('立绘:只认 Characters 下的 Spine 骨架,自带三件套', () => {
  const catalog = buildCatalog({
    entries: [
      entry('Assets/Adventure/ImportChara/1001001.chapter.asset', 'story'),
      ...spine('Characters/HighQuality/general/ch_1001001', 'ch_1001001_b'),
      // 缩略头像不是立绘,不能被当成立绘收进来。
      entry('Assets/AssetBundles/Sprites/Chara/Thumb_001/chara_1001001_2_1.png', 'chara', ['texture']),
      entry('Assets/AssetBundles/Sound/Voice/ImportChara/1001001/TSKM03002_000001.ogg', 'voice', ['audio']),
      ...spine('Cutin/Characters/HighQuality/general/1001001', 'bc_1001001'),
    ],
  })
  const role = findRole(catalog, '1001001')
  assert.equal(role.key, '1001001_b')
  assert.equal(role.variant, 'b')
  assert.equal(role.chapters.length, 1)
  assert.equal(role.voice.length, 1)
  assert.equal(role.movie.length, 1)
  // 三件套按同目录同主干配对,不缺件。
  assert.ok(role.portrait.skel.key.endsWith('ch_1001001_b.skel.bytes'))
  assert.ok(role.portrait.atlas.key.endsWith('ch_1001001_b.atlas.txt'))
  assert.deepEqual(role.portrait.textures.map((item) => item.key.split('/').pop()), ['ch_1001001_b.png'])
})

test('插画:Stills 归插画,不当成全身立绘', () => {
  const catalog = buildCatalog({
    entries: [
      entry('Assets/Adventure/ImportChara/1001001.chapter.asset', 'story'),
      ...spine('Stills/st_1001001', 'st_1001001'),
    ],
  })
  const role = findRole(catalog, '1001001')
  assert.equal(role.portrait, null)
  assert.equal(role.stills.length, 1)
  assert.equal(role.stills[0].id, 'st_1001001')
  assert.equal(catalog.counts.picture, 1)
  assert.equal(catalog.counts.portrait, 0)
})

test('角色:只有语音没有剧情的角色也要列出来', () => {
  const catalog = buildCatalog({
    entries: [entry('Assets/AssetBundles/Sound/Voice/ImportChara/1027001/x_000001.ogg', 'voice', ['audio'])],
  })
  assert.deepEqual(catalog.chara.roles.map((role) => [role.key, role.chapters.length, role.voice.length]), [['1027001', 0, 1]])
})

test('角色:同号不同衣装是两个角色,剧情与语音共享、立绘与抽卡各自独立', () => {
  const catalog = buildCatalog({
    entries: [
      entry('Assets/Adventure/ImportChara/1001001.chapter.asset', 'story'),
      ...spine('Characters/HighQuality/general/ch_1001001', 'ch_1001001_b'),
      ...spine('Characters/HighQuality/general/ch_1001001', 'ch_1001001_c'),
      entry('Assets/AssetBundles/Sound/Voice/ImportChara/1001001/a_000001.ogg', 'voice', ['audio']),
      ...spine('GachaCharaAnim/HighQuality/general/tf_1001001', 'tf_1001001_b'),
    ],
  })
  const roles = catalog.chara.roles
  assert.deepEqual(roles.map((role) => role.key), ['1001001_b', '1001001_c'])
  assert.equal(roles[0].chapters.length, 1)
  assert.equal(roles[1].chapters.length, 1)
  assert.equal(roles[0].voice.length, 1)
  assert.equal(roles[1].voice.length, 1)
  // 抽卡演出只属于对应衣装,不串台。
  assert.equal(roles[0].movie.length, 1)
  assert.equal(roles[1].movie.length, 0)
  // 深链只给号不带衣装时,回落到第一套。
  assert.equal(findRole(catalog, '1001001').key, '1001001_b')
})

test('活动封面:按 EventQuest/LOGO 收进封面池,不当成角色立绘', () => {
  const catalog = buildCatalog({
    entries: [entry('Assets/AssetBundles/Sprites/EventQuest/LOGO/event_logo_13010.png', 'ui', ['texture'])],
  })
  assert.deepEqual(catalog.covers.map((cover) => cover.id), ['event_logo_13010'])
  assert.equal(catalog.counts.picture, 0)
  assert.equal(catalog.counts.portrait, 0)
})

test('深链:能按章节号找回条目与所属区域', () => {
  const catalog = buildCatalog({
    entries: [
      entry('Assets/Adventure/MainScenario/MainScenario0001.chapter.asset', 'story'),
      entry('Assets/Adventure/ImportChara/1002002.chapter.asset', 'story'),
    ],
  })
  assert.equal(findChapter(catalog, '1002002').area.id, 'chara')
  assert.equal(findChapter(catalog, 'MainScenario0001').area.id, 'main')
  assert.equal(findChapter(catalog, '404'), null)
})

test('目录:索引形状不对时直接报错', () => {
  assert.throws(() => buildCatalog({ entries: null }))
  assert.throws(() => buildCatalog(null))
})

test('正文还原:剥掉行内标记,把字面量 \\n 还原成换行', () => {
  assert.equal(storyText('「うふふ<emoji=heart04>」'), '「うふふ」')
  assert.equal(storyText('第一行\\n第二行'), '第一行\n第二行')
  assert.equal(storyText('  \n  缩进前空白  '), '缩进前空白')
  assert.equal(storyText(undefined), '')
  assert.equal(storyText(12), '12')
})
