/**
 * 骨架变体的语义判别。
 *
 * 同一个角色号下面挂着一堆字母后缀的骨架(`_b` `_c` `_f` `_m0` `_m1`),
 * 文件名不告诉你哪个是图鉴里站着的全身立绘。实测它们的 atlas 区域名是自解释的:
 *
 * | 变体 | 典型区域名 | 实际是什么 |
 * | --- | --- | --- |
 * | `_m0` `_m1` | `b_head` `face1_eye` `b_hair_BR` | 全身立绘(有五官皮肤) |
 * | `_b` | `b_eff_b2_1` `b_wepon3` `b_eff_kira5` | 战斗单位(只有特效与武器) |
 * | `_c` | `ch_1001001_c` `01_star_01` `ch_c_light` | 角色卡(名片) |
 * | `_f` | `b_wepon1` | 武器 |
 *
 * 所以按**区域名**判类,不靠字母猜——字母是导出工具的产物,不是游戏语义。
 *
 * @module viewer/app/core/spine-meta
 */

/** 区域行的形状:每行一个区域名,缩进的行是它的属性。 */
const REGION_RE = /^([^\s:][^\n]*)$/gmu

/**
 * 取 atlas 里的区域名。
 *
 * atlas 的行只有两种:``键:值``(页属性或区域属性)与裸名字(页名或区域名)。
 * 页名就是贴图文件名,按扩展名排掉,剩下的裸名字全是区域。
 * @param {string} text - atlas 文本。
 * @returns {string[]} 区域名列表。
 */
export function atlasRegions(text) {
  if (typeof text !== 'string') return []
  const names = []
  for (const raw of text.split('\n')) {
    const line = raw.replace(/\r$/u, '').trim()
    if (!line || line.includes(':')) continue
    if (/\.(png|jpe?g|webp)$/iu.test(line)) continue
    names.push(line)
  }
  return names
}

/**
 * 判别一套骨架属于哪类素材。
 * @param {string} text - atlas 文本。
 * @returns {{kind: 'portrait'|'battle'|'card'|'weapon'|'unknown', label: string, hasFace: boolean, regions: number}} 判别结果。
 */
export function classifyAtlas(text) {
  const regions = atlasRegions(text)
  // 立绘至少要有五官和身体两部分。只看有没有 face 会误判两种骨架:
  // 一些角色把五官拆在 m0、身体放在 m1(1036001 就是这样),m0 只有
  // eye/cheek/mouth 没有身体,挂上去只能看到一张浮空的脸。
  const hasFace = regions.some((name) => /^(?:face\d*_|eye_\d|cheek|eyebrow|mouth_\d|nose$)/u.test(name))
  const hasBody = regions.some((name) => /^(?:n_body|b_body|b_bust|b_head|b_leg_|b_arm_|b_skirt_|b_hair_)/u.test(name))
  const battle = regions.some((name) => /^b_eff/u.test(name))
  const weapon = regions.some((name) => /^b_wepon/u.test(name))
  const card = regions.some((name) => /^ch_c_light$/u.test(name) || /^0\d_star_/u.test(name))
  if (hasFace && hasBody) return { kind: 'portrait', label: '立绘', hasFace, regions: regions.length }
  if (battle) return { kind: 'battle', label: '战斗单位', hasFace, regions: regions.length }
  if (card) return { kind: 'card', label: '角色卡', hasFace, regions: regions.length }
  if (weapon) return { kind: 'weapon', label: '武器', hasFace, regions: regions.length }
  return { kind: 'unknown', label: '未知素材', hasFace, regions: regions.length }
}

/**
 * 读一个 atlas 并判类。失败不抛:返回 unknown,让页面继续显示别的。
 * @param {string} url - atlas 地址。@param {typeof fetch} [fetchImpl] - 可注入的取源。
 * @returns {Promise<{kind: string, label: string, hasFace: boolean, regions: number}>} 判别结果。
 */
export async function readAtlasKind(url, fetchImpl) {
  try {
    const response = await (fetchImpl ?? fetch)(url)
    if (!response.ok) return { kind: 'unknown', label: '未知素材', hasFace: false, regions: 0 }
    return classifyAtlas(await response.text())
  } catch {
    return { kind: 'unknown', label: '未知素材', hasFace: false, regions: 0 }
  }
}
