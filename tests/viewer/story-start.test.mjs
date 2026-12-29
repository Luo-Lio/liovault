import assert from 'node:assert/strict'
import test from 'node:test'
import { playerEpisodeRange, playerStartIndex } from '../../viewer/app/core/story-start.js'

/** @param {object[]} instructions - 指令表。 @returns {{instructions: object[]}} 剧本程序。 */
function program(instructions) {
  return { instructions }
}

/** @param {string} op - 指令名。 @param {unknown[]} args - 参数。 @returns {object} 指令。 */
function instruction(op, args = []) {
  return { op, args }
}

test('起点:缺程序、空指令、缺单集都从 0 开始', () => {
  assert.equal(playerStartIndex(null, { label: 'x', title: 'y' }), 0)
  assert.equal(playerStartIndex({}, { label: 'x', title: 'y' }), 0)
  assert.equal(playerStartIndex(program([]), { label: 'x', title: 'y' }), 0)
  assert.equal(playerStartIndex(program([instruction('text', ['', 'a'])]), null), 0)
})

test('起点:label 精确命中优先于标题卡，空 label 不参与匹配', () => {
  const list = [
    instruction('bg', ['bg_1']),
    instruction('label', ['episode-2']),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第2話,第二集,P']),
  ]
  assert.equal(playerStartIndex(program(list), { label: 'episode-2', title: '第二集' }), 1)
  assert.equal(playerStartIndex(program(list), { label: 'EPISODE-2', title: '第二集' }), 1)
  assert.equal(playerStartIndex(program(list), { label: '', title: '第二集' }), 0)
  assert.equal(playerStartIndex(program(list), { label: 'episode-1', title: '第二集' }), 0)
})

test('起点:标题卡命中时退到紧邻的前一个 bg，背景不留上一集', () => {
  const list = [
    instruction('bg', ['bg_1']),
    instruction('text', ['', '第一集']),
    instruction('bg', ['bg_2']),
    instruction('wait', [1]),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第2話,第二集,P']),
  ]
  assert.equal(playerStartIndex(program(list), { title: '第二集' }), 2)
})

test('起点:标题卡回找 bg 不跨过上一集 endscenario 与 label', () => {
  const list = [
    instruction('bg', ['bg_1']),
    instruction('text', ['', '第一集']),
    instruction('endscenario'),
    instruction('zoomcamera', ['SpriteCamera', '1']),
    instruction('wait', [1]),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第2話,第二集,P']),
    instruction('text', ['', '第二集']),
    instruction('endscenario'),
    instruction('label', ['episode-3']),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第3話,第三集,P']),
  ]
  assert.equal(playerStartIndex(program(list), { title: '第二集' }), 5)
  assert.equal(playerStartIndex(program(list), { title: '第三集' }), 9)
})

test('起点:同一 label 多次出现时按集序号选对应分段，选不到继续兜底', () => {
  const list = [
    instruction('label', ['main20100']),
    instruction('text', ['', '第0话']),
    instruction('endscenario'),
    instruction('label', ['main20101']),
    instruction('text', ['', '第1话']),
    instruction('endscenario'),
    instruction('label', ['main20112']),
    instruction('text', ['', '第♥话']),
    instruction('endscenario'),
  ]
  const episodes = [{ label: 'main20100' }, { label: 'main20101' }, { label: 'main20100' }]
  assert.equal(playerStartIndex(program(list), { label: 'main20100' }, 0, { episodes }), 0)
  assert.equal(playerStartIndex(program(list), { label: 'main20100' }, 2, { episodes }), 6)
  assert.equal(playerStartIndex(program(list), { label: 'main20101' }, 1, { episodes }), 3)
})

test('起点:标题卡前没有 bg 时从标题卡本身开始', () => {
  const list = [instruction('text', ['', '开头']), instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第2話,第二集,P'])]
  assert.equal(playerStartIndex(program(list), { title: '第二集' }), 1)
})

test('起点:非 Title 精灵、标题不完整或无标题都退回 0，不猜位置', () => {
  const list = [
    instruction('sprite', ['AE_0010', '', 'EffectF']),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第2話,第二集,P']),
  ]
  assert.equal(playerStartIndex(program(list), { title: '第二' }), 0)
  assert.equal(playerStartIndex(program(list), { title: '不存在' }), 0)
  assert.equal(playerStartIndex(program(list), { title: '' }), 0)
  assert.equal(playerStartIndex(program(list), {}), 0)
})

test('起点:同标题不同话号按标题卡的话号区分，全角数字可匹配', () => {
  const list = [
    instruction('bg', ['bg_1']),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第１話,同じ題,P']),
    instruction('bg', ['bg_2']),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第♥話,同じ題,P']),
  ]
  assert.equal(playerStartIndex(program(list), { title: '同じ題', scenarioNo: '第1話' }), 0)
  assert.equal(playerStartIndex(program(list), { title: '同じ題', scenarioNo: '第♥話' }), 2)
  assert.equal(playerStartIndex(program(list), { title: '同じ題', scenarioNo: '第３話' }), 0)
})

test('起点:没有 Title 卡的追加集按 endscenario 分段回退，序号越界仍从 0 开始', () => {
  const list = [
    instruction('bg', ['bg_1']),
    instruction('sprite', ['Title', '', 'Title', '', '', '', '', '', '', '', '', '', '第１話,同じ題,P']),
    instruction('text', ['', '第一集']),
    instruction('endscenario', []),
    instruction('bg', ['bg_2']),
    instruction('text', ['', '第二集']),
    instruction('endscenario', []),
    instruction('bg', ['bg_3']),
    instruction('text', ['', '追加集']),
  ]
  assert.equal(playerStartIndex(program(list), { title: '同じ題', scenarioNo: '第♥話' }, 2), 7)
  assert.equal(playerStartIndex(program(list), { title: '同じ題', scenarioNo: '第♥話' }, 1), 4)
  assert.equal(playerStartIndex(program(list), { title: '同じ題', scenarioNo: '第♥話' }, 9), 0)
})

test('起点:普通五集按前四个 endscenario 后的指令开始第五集', () => {
  const list = [
    instruction('text', ['', '第一集']),
    instruction('endscenario'),
    instruction('text', ['', '第二集']),
    instruction('endscenario'),
    instruction('text', ['', '第三集']),
    instruction('endscenario'),
    instruction('text', ['', '第四集']),
    instruction('endscenario'),
    instruction('text', ['', '第♥話']),
    instruction('endscenario'),
  ]

  assert.equal(playerStartIndex(program(list), { scenarioNo: '第♥話' }, 4), 8)
})

test('起点:endscenario 后有 label、bg 和 Title 卡时只计一个分集边界', () => {
  const titleCard = (scenario) => instruction('sprite', [
    'Title', '', 'Title', '', '', '', '', '', '', '', '', '', `${scenario},共通标题,P`,
  ])
  const list = [
    instruction('bg', ['bg_1']),
    titleCard('第1話'),
    instruction('text', ['', '第一集']),
    instruction('endscenario'),
    instruction('label', ['episode-2']),
    instruction('bg', ['bg_2']),
    titleCard('第2話'),
    instruction('text', ['', '第二集']),
    instruction('endscenario'),
    instruction('label', ['episode-3']),
    instruction('bg', ['bg_3']),
    titleCard('第3話'),
    instruction('text', ['', '第三集']),
    instruction('endscenario'),
    instruction('label', ['episode-4']),
    instruction('bg', ['bg_4']),
    titleCard('第4話'),
    instruction('text', ['', '第四集']),
    instruction('endscenario'),
    instruction('label', ['episode-5']),
    instruction('bg', ['bg_5']),
    instruction('text', ['', '第♥話']),
  ]

  assert.equal(playerStartIndex(program(list), { scenarioNo: '第♥話' }, 4), 19)
})

test('起点:同一集的多个 endscenario 合并到下一段前最后一个边界', () => {
  const list = [
    instruction('text', ['', '第一集']),
    instruction('endscenario'),
    instruction('fadeout'),
    instruction('endscenario'),
    instruction('label', ['episode-2']),
    instruction('text', ['', '第二集']),
    instruction('endscenario'),
    instruction('fadeout'),
    instruction('endscenario'),
    instruction('label', ['episode-3']),
    instruction('text', ['', '第三集']),
    instruction('endscenario'),
    instruction('fadeout'),
    instruction('endscenario'),
    instruction('label', ['episode-4']),
    instruction('text', ['', '第四集']),
    instruction('endscenario'),
    instruction('label', ['episode-5']),
    instruction('text', ['', '第♥話']),
    instruction('endscenario'),
  ]

  assert.equal(playerStartIndex(program(list), { scenarioNo: '第♥話' }, 4), 17)
})

test('起点:空节目或没有边界时仍从 0 开始', () => {
  assert.equal(playerStartIndex(program([]), { scenarioNo: '第♥話' }, 4), 0)
  assert.equal(playerStartIndex(program([instruction('text', ['', '整章'])]), { scenarioNo: '第♥話' }, 4), 0)
})

test('起点:标题卡大小写与空白 title 都按实际字符串匹配，缺失 args 不抛错', () => {
  const list = [
    instruction('bg', ['bg_1']),
    instruction('sprite', ['Title', '', 'title', '', '', '', '', '', '', '', '', '', '第2話, 第二集 ,P']),
    { op: 'sprite' },
  ]
  assert.equal(playerStartIndex(program(list), { title: '第二集' }), 0)
  assert.equal(playerStartIndex(program(list), { title: '第二集 ' }), 0)
})

test('集范围:从起点到本集第一个 endscenario 为止，不跨到下一集', () => {
  const list = [
    instruction('label', ['main00101']),
    instruction('text', ['春', '第一集']),
    instruction('endscenario'),
    instruction('label', ['main00102']),
    instruction('text', ['春', '第二集上半']),
    instruction('endscenario'),
    instruction('endscenario'),
    instruction('label', ['main00103']),
    instruction('text', ['春', '第三集']),
    instruction('endscenario'),
  ]

  assert.deepEqual(playerEpisodeRange(program(list), 0), { start: 0, end: 2 })
  assert.deepEqual(playerEpisodeRange(program(list), 3), { start: 3, end: 5 })
  assert.deepEqual(playerEpisodeRange(program(list), 7), { start: 7, end: 9 })
})

test('集范围:没有 endscenario 时到指令表末尾，空程序或越界起点收敛', () => {
  const list = [
    instruction('bg', ['bg_1']),
    instruction('text', ['春', '整章一集']),
  ]

  assert.deepEqual(playerEpisodeRange(program(list), 0), { start: 0, end: 2 })
  assert.deepEqual(playerEpisodeRange(program(list), 1), { start: 1, end: 2 })
  assert.deepEqual(playerEpisodeRange(program(list), 99), { start: 2, end: 2 })
  assert.deepEqual(playerEpisodeRange(program(list), -3), { start: 0, end: 2 })
  assert.deepEqual(playerEpisodeRange(null, 0), { start: 0, end: 0 })
  assert.deepEqual(playerEpisodeRange({}, 4), { start: 0, end: 0 })
})
