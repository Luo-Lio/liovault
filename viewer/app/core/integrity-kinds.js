/**
 * 索引完整性的按类型统计：把 /stats.json 的 kindProgress 变成可渲染的行。
 *
 * 服务端口径见 host/stats.py：total 是某 kind 的条目数，done 是扣掉真缺口
 * 后的完成数（metadata 条目算完成）。旧响应、读不出的代际与空代际可能没有
 * 这个字段，前端不能因此报错，也不能把「未知」画成「完整」。
 */

/** kind 到中文名。表里没有的 kind 由 kindLabel 原样返回，不猜含义。 */
export const KIND_LABELS = Object.freeze({
  story: '剧情',
  chara: '角色',
  voice: '语音',
  bgm: '背景音乐',
  se: '音效',
  bg: '背景',
  bgv: '背景视频',
  cutin: '过场',
  anim: '动画',
  effect: '特效',
  live2d: 'Live2D',
  charastand: '立绘',
  scene: '场景',
  'scene-thumb': '缩略图',
  'scene-icon': '场景图标',
  text: '文本',
  photo: '照片',
  card: '卡面',
  adult: '成人内容',
  gallery: '图鉴',
  picturebook: '图鉴',
  icon: '图标',
  ui: '界面',
  font: '字体',
  other: '其他',
})

/**
 * 判断一个值是不是普通记录（对象、非 null、非数组）。
 * @param {unknown} value - 待判断的值。
 * @returns {boolean} 是对象记录时为 true。
 */
function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/**
 * 把计数规范成非负整数。
 * @param {unknown} value - 服务端给的数字。
 * @returns {number|null} 有限非负数向下取整；其它值返回 null，由调用方决定跳过。
 */
function countOf(value) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return null
  // 计数只可能是整数；小数按向下取整，避免 done 被高估。
  return Math.floor(value)
}

/**
 * 缺口分布里某 kind 的条数，作为 done 缺失时的还原依据。
 * @param {unknown} gaps - /stats.json 条目的 gaps 字段。
 * @param {string} kind - 条目类型。
 * @returns {number|null} 该 kind 的缺口数；结构不符或没有记录时为 null。
 */
function gapCountOf(gaps, kind) {
  if (!isRecord(gaps) || !isRecord(gaps.kinds)) return null
  return countOf(gaps.kinds[kind])
}

/**
 * kind 的中文名；未知 kind 原样返回，空值返回空串。
 * @param {unknown} kind - 条目类型。
 * @returns {string} 中文标签或原始 kind。
 */
export function kindLabel(kind) {
  if (typeof kind !== 'string') return ''
  const key = kind.trim()
  if (!key) return ''
  // 用自有属性判断，避免 toString、constructor 这类原型键被当成已知类型。
  return Object.prototype.hasOwnProperty.call(KIND_LABELS, key)
    ? KIND_LABELS[key]
    : key
}

/**
 * 按「有缺口在前 → 缺口多在前 → total 大在前 → 中文名」排序。
 * @param {object} a - 一行统计。
 * @param {object} b - 一行统计。
 * @returns {number} 排序比较值。
 */
function compareRows(a, b) {
  const aGap = a.missing > 0 ? 1 : 0
  const bGap = b.missing > 0 ? 1 : 0
  if (aGap !== bGap) return bGap - aGap
  if (a.missing !== b.missing) return b.missing - a.missing
  if (a.total !== b.total) return b.total - a.total
  const byLabel = a.label.localeCompare(b.label, 'zh-Hans-CN')
  return byLabel !== 0 ? byLabel : a.kind.localeCompare(b.kind, 'zh-Hans-CN')
}

/**
 * 把 kindProgress 展开成按展示顺序排好的行。
 *
 * 非法输入不抛错：非对象整体返回空数组；单个 kind 的 total 缺失或非法时
 * 跳过该 kind；done 缺失时用 gaps.kinds 还原，连缺口数也没有才跳过；
 * done 为负夹到 0，done > total 夹到 total。
 *
 * @param {unknown} kindProgress - /stats.json 条目的 kindProgress。
 * @param {unknown} [gaps] - 同一条目的 gaps，仅在 done 缺失时用于还原完成数。
 * @returns {Array<{kind: string, label: string, total: number, done: number,
 *   missing: number, complete: boolean}>} 统计行；没有可用数据时为空数组。
 * 时间 O(kind 数 × 排序开销)，空间 O(kind 数)。
 */
export function kindRows(kindProgress, gaps) {
  if (!isRecord(kindProgress)) return []

  const rows = []
  Object.keys(kindProgress).forEach((kind) => {
    if (!kind.trim()) return
    const entry = kindProgress[kind]
    if (!isRecord(entry)) return

    const total = countOf(entry.total)
    if (total === null) return

    let done
    if (typeof entry.done === 'number' && Number.isFinite(entry.done)) {
      // 负值夹到 0，超过 total 夹到 total：坏数据不能让「缺少数」变成负数。
      done = Math.max(0, Math.min(Math.floor(entry.done), total))
    } else {
      const missingFromGaps = gapCountOf(gaps, kind)
      if (missingFromGaps === null) return
      done = Math.max(0, total - missingFromGaps)
    }

    const missing = Math.max(0, total - done)
    rows.push({
      kind,
      label: kindLabel(kind),
      total,
      done,
      missing,
      complete: missing === 0,
    })
  })

  return rows.sort(compareRows)
}
