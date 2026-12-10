import assert from 'node:assert/strict'
import test from 'node:test'
import { argNumber, argText, backgroundUrl, findStoryEntry, interpretStory, parseTitleBand, storyVoiceNames } from '../../viewer/app/core/story.js'

/** @returns {object} 一份最小索引:一个剧本条目加一个背景条目。 */
function index() {
  return {
    entries: [
      {
        key: 'story/1002002.json', kind: 'other', group: 'story', tags: ['story-program'],
        files: [{ path: 'story/1002002.json', role: 'text', bytes: 10, sha256: 'a' }],
        ext: { chapter: '1002002', commands: 2 },
      },
      {
        key: 'Assets/AssetBundles/Adventure/BackGrounds/HighQuality/bg_adv_020_1.png',
        kind: 'bg', group: 'bg_adv_020_1', tags: [],
        files: [{ path: 'assets/bg/d16b3651/bg_adv_020_1.png', role: 'texture', bytes: 1, sha256: 'b' }],
        ext: {},
      },
    ],
  }
}

test('剧本条目:按章节命中,缺章节时取第一个,没有时返回 null', () => {
  assert.equal(findStoryEntry(index(), '1002002').key, 'story/1002002.json')
  assert.equal(findStoryEntry(index()).key, 'story/1002002.json')
  assert.equal(findStoryEntry(index(), '9999'), null)
  assert.equal(findStoryEntry({ entries: [] }), null)
})

test('剧本条目:entries 不是数组时直接报错', () => {
  assert.throws(() => findStoryEntry({ entries: null }))
})

test('剧本程序:保留 op/args/line,允许空字符串参数', () => {
  const parsed = interpretStory({
    schema: 1, game: 'tskx', key: 'Assets/x.chapter.asset',
    instructions: [{ op: 'bg', args: ['bg_adv_020_1', '0.5', ''], line: 1 }],
  })
  assert.equal(parsed.key, 'Assets/x.chapter.asset')
  assert.deepEqual(parsed.instructions[0].args, ['bg_adv_020_1', '0.5', ''])
  assert.equal(parsed.instructions[0].line, 1)
})

test('剧本程序:数值单元格按原类型保留,不被强转成字符串', () => {
  const parsed = interpretStory({
    schema: 1, key: 'k',
    instructions: [{ op: 'bg', args: ['bg_adv_020_1', 0.5, ''], line: 1 }],
  })
  assert.equal(parsed.instructions[0].args[1], 0.5)
  assert.equal(typeof parsed.instructions[0].args[1], 'number')
})

test('语音名:只收 text 第三列与 bgvoice 第一列,去重保序', () => {
  const program = {
    instructions: [
      { op: 'text', args: ['', '台词', 'a014_002_0001'] },
      { op: 'bgvoice', args: ['bgv_001', ''] },
      { op: 'text', args: ['', '再来', 'a014_002_0001'] },
      { op: 'text', args: ['', '没有语音', ''] },
      { op: 'se', args: ['SE_3001'] },
    ],
  }
  assert.deepEqual(storyVoiceNames(program), ['a014_002_0001', 'bgv_001'])
  assert.deepEqual(storyVoiceNames({}), [])
})

test('参数读取:文本与数值各走一条路,缺列与坏值都有兜底', () => {
  const args = ['bg_adv_020_1', 0.5, '', null, '2.25', Number.NaN, undefined]
  assert.equal(argText(args, 0), 'bg_adv_020_1')
  assert.equal(argText(args, 1), '0.5')
  assert.equal(argText(args, 3), '')
  assert.equal(argText(args, 6), '')
  assert.equal(argNumber(args, 1, -1), 0.5)
  assert.equal(argNumber(args, 4, -1), 2.25)
  assert.equal(argNumber(args, 3, -1), -1)
  assert.equal(argNumber(args, 5, -1), -1)
  assert.equal(argNumber(args, 6, -1), -1)
})

test('剧本程序:schema、args、line 不合法都要拒绝', () => {
  const base = () => ({ schema: 1, game: 'tskx', key: 'k', instructions: [{ op: 'text', args: [], line: 3 }] })
  const mutate = [
    (doc) => { doc.schema = 2 },
    (doc) => { doc.instructions = 'no' },
    (doc) => { doc.instructions[0].args = null },
    (doc) => { doc.instructions[0].line = 1.5 },
    (doc) => { doc.instructions[0].op = 7 },
    (doc) => { doc.instructions[0].args = [null] },
    (doc) => { doc.instructions[0].args = [true] },
    (doc) => { doc.instructions[0].args = [Number.NaN] },
  ]
  for (const apply of mutate) {
    const doc = base()
    apply(doc)
    assert.throws(() => interpretStory(doc))
  }
})

test('背景地址:按名字命中 texture 角色;缺失或无 texture 时返回 null', () => {
  const url = backgroundUrl(index(), '/library/tskx/', 'bg_adv_020_1')
  assert.ok(url.endsWith('/assets/bg/d16b3651/bg_adv_020_1.png'), url)
  assert.equal(backgroundUrl(index(), '/library/tskx/', 'bg_absent'), null)

  const noTexture = index()
  noTexture.entries[1].files[0].role = 'text'
  assert.equal(backgroundUrl(noTexture, '/library/tskx/', 'bg_adv_020_1'), null)
})

test('标题卡文案:三段拆成集数、标题与配色变体', () => {
  assert.deepEqual(parseTitleBand('第１話,フィオナ会長の弱点？,P'), {
    label: '第１話', title: 'フィオナ会長の弱点？', variant: 'P',
  })
  // 只有两段时按蓝色套;多余的逗号不吞掉标题里的后半段。
  assert.deepEqual(parseTitleBand('第２話,会長のお買い物'), {
    label: '第２話', title: '会長のお買い物', variant: 'B',
  })
  assert.deepEqual(parseTitleBand('第３話,タイトル,z'), {
    label: '第３話', title: 'タイトル', variant: 'B',
  })
  // 逗号超过三段:第四段及之后不再参与,避免把备注粘进标题。
  assert.deepEqual(parseTitleBand('第４話,タイトル,P,補足'), {
    label: '第４話', title: 'タイトル', variant: 'P',
  })
})

test('标题卡文案:空行与全空字段不画卡片', () => {
  assert.equal(parseTitleBand(''), null)
  assert.equal(parseTitleBand('   '), null)
  assert.equal(parseTitleBand(undefined), null)
  assert.equal(parseTitleBand(null), null)
  assert.equal(parseTitleBand(',,'), null)
  assert.equal(parseTitleBand(',P'), null)
  // 只有集数也是合法文案(副标题由上层决定显示与否)。
  assert.deepEqual(parseTitleBand('第１話'), { label: '第１話', title: '', variant: 'B' })
})
